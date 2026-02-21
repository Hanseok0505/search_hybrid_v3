from __future__ import annotations

import os
import re
import json
import hashlib
import time
from typing import List, Dict, Any, Optional, Tuple

from src.common.config import env, env_bool
from src.llm.gateway import gateway
from src.common.metrics import RERANK_CALLS, RERANK_LAT

try:
    import redis  # type: ignore
except Exception:
    redis = None  # noqa


RX_CODE = re.compile(r"\b(CO-\d{4}-\d+|NCR-\d{4}-\d+|RFI-\d{4}-\d+|ACT-[A-Z0-9-]+|DWG-[A-Z0-9-]+|[A-Z]-\d{3})\b")
SECTION_BOOST = ["원인", "대책", "조치", "지연", "리스크", "이슈", "Issue", "Risk", "Action", "Mitigation"]


def extract_codes(q: str) -> List[str]:
    return list(dict.fromkeys(RX_CODE.findall(q or "")))


def _llm_available() -> bool:
    return bool(getattr(gateway, "enabled", False))


def _redis_client():
    if redis is None:
        return None
    try:
        return redis.from_url(env("REDIS_URL"))
    except Exception:
        return None


def _cache_key(query: str, items: List[Dict[str, Any]], mode: str) -> str:
    ids = [str(x.get("chunk_id") or x.get("id") or "") for x in items]
    raw = json.dumps({"q": query, "ids": ids, "mode": mode}, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return "rerank:" + hashlib.sha256(raw).hexdigest()


def _cache_get_order(query: str, items: List[Dict[str, Any]], mode: str) -> Optional[List[str]]:
    if not env_bool("RERANK_CACHE_ENABLED", "true"):
        return None
    r = _redis_client()
    if not r:
        return None
    try:
        v = r.get(_cache_key(query, items, mode))
        if not v:
            return None
        obj = json.loads(v)
        if isinstance(obj, dict) and isinstance(obj.get("order"), list):
            return [str(x) for x in obj["order"]]
        if isinstance(obj, list):
            return [str(x) for x in obj]
        return None
    except Exception:
        return None


def _cache_set_order(query: str, items: List[Dict[str, Any]], mode: str, order: List[str]) -> None:
    if not env_bool("RERANK_CACHE_ENABLED", "true"):
        return
    r = _redis_client()
    if not r:
        return
    ttl = int(os.getenv("RERANK_CACHE_TTL_SEC", "300"))
    try:
        r.setex(_cache_key(query, items, mode), ttl, json.dumps({"order": order}, ensure_ascii=False))
    except Exception:
        return


def heuristic_rerank(query: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Cheap rerank using precomputed lightweight features when available."""
    codes = [c for c in (extract_codes(query) or []) if c]
    ql = (query or "").lower()
    table_need = any(k in ql for k in ["boq","bill of quantity","내역","내역서","단가","수량","견적","금액","공사비","budget","cost"])

    out: List[Dict[str, Any]] = []
    for it in items:
        base = float(it.get("feature_score") or it.get("fused_score") or 0.0)
        score = base

        # Fallback path (older results without feature_score)
        if it.get("feature_score") is None:
            hay = " ".join(
                [
                    str(it.get("title", "") or ""),
                    str(it.get("section", "") or ""),
                    str(it.get("snippet", "") or ""),
                    json.dumps(it.get("doc_meta", {}).get("refs", {}), ensure_ascii=False),
                ]
            )
            for c in codes:
                if c and c in hay:
                    score += 2.0

            sec = (it.get("section", "") or "")
            for kw in SECTION_BOOST:
                if kw in sec:
                    score += 0.3
        else:
            # micro-adjustments to break ties
            score += 0.08 * float(it.get("section_match") or 0)
            score += 0.05 * float(min(int(it.get("kg_overlap") or 0), 4))
            if table_need and bool(it.get("is_table")):
                score += 0.25

        it2 = dict(it)
        it2["rerank_score"] = float(score)
        out.append(it2)

    out.sort(key=lambda x: x.get("rerank_score", 0.0), reverse=True)
    return out


def _score_margin(items: List[Dict[str, Any]]) -> float:
    # Use fused_score when available. Margin small => uncertainty => LLM rerank helps.
    scores = [float(x.get("fused_score", 0.0) or 0.0) for x in items if x.get("type") == "chunk"]
    if len(scores) < 3:
        return 999.0
    s1, s3 = scores[0], scores[2]
    return float(s1 - s3)


def _should_use_llm(query: str, chunk_items: List[Dict[str, Any]], force: bool = False) -> bool:
    if force:
        return True
    gate = os.getenv("RERANK_LLM_GATE", "auto").strip().lower()
    ql = (query or "").lower()
    wants_explain = any(k in ql for k in ["요약", "원인", "대책", "조치", "분석", "대응", "리스크", "이슈", "지연"])
    has_codes = bool(extract_codes(query))

    if gate == "always":
        return True
    if gate == "explain_only":
        return wants_explain
    # auto
    margin_th = float(os.getenv("RERANK_LLM_MARGIN_THRESHOLD", "0.15"))
    margin = _score_margin(chunk_items)
    return wants_explain or has_codes or (margin < margin_th)


def llm_rerank(query: str, items: List[Dict[str, Any]], topn: int = 20) -> List[Dict[str, Any]]:
    take = items[:topn]
    if len(take) <= 2:
        return take

    t0 = time.time()
    cached = _cache_get_order(query, take, mode="llm")
    if cached:
        RERANK_CALLS.labels(mode="llm", outcome="cache_hit").inc()
        RERANK_LAT.labels(mode="llm", outcome="cache_hit").observe(time.time() - t0)
        pos = {cid: i for i, cid in enumerate(cached)}
        ranked = sorted(take, key=lambda x: pos.get(str(x.get("chunk_id")), 10**9))
        return ranked

    max_tokens = int(os.getenv("RERANK_LLM_MAX_TOKENS", "260"))
    sn_chars = int(os.getenv("RERANK_LLM_SNIPPET_CHARS", "280"))

    codes = (extract_codes(query) or [])[:8]

    payload = {
        "q": query,
        "codes": codes,
        "f_desc": "f=[feature_score, code_match, kg_overlap, section_match, doc_type_match]",
        "items": [
            {
                "id": it.get("chunk_id"),
                "d": it.get("doc_id"),
                "dt": (it.get("doc_type") or ""),
                "t": _trunc(it.get("title") or "", 80),
                "s": _trunc(it.get("section") or "", 60),
                "x": _trunc(it.get("snippet") or "", sn_chars),
                "f": [
                    round(float(it.get("feature_score") or it.get("fused_score") or 0.0), 6),
                    int(it.get("code_match") or 0),
                    int(it.get("kg_overlap") or 0),
                    int(it.get("section_match") or 0),
                    int(it.get("doc_type_match") or 0),
                ],
            }
            for it in items[:max_items]
        ],
    }

    sys = (
        "You rerank retrieved chunks for an enterprise construction search assistant.\n"
        "Input JSON: {q, codes, items[]}. Each item has id and f=[score, code_match, kg_overlap, section_match, doc_type_match].\n"
        "Return JSON only: {\"order\": [<id>, ...]}.\n"
        "Rules: If codes exist, prioritize direct code matches (higher f[1]) and relevant sections.\n"
        "Otherwise prioritize overall relevance (f[0]) plus helpful section/graph overlaps (f[2], f[3]) and doc_type match (f[4]).\n"
        "Do not add explanations."
    )

    order: List[str] = []
    try:
        resp = gateway.chat_text(
            [
                {"role": "system", "content": sys},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_tokens=max_tokens,
            temperature=0.0,
        )
        txt = resp.text
        obj = json.loads(txt) if txt else {}
        if isinstance(obj, dict) and isinstance(obj.get("order"), list):
            order = [str(x) for x in obj["order"]]
    except Exception:
        order = []

    if not order:
        RERANK_CALLS.labels(mode="llm", outcome="llm_failed").inc()
        RERANK_LAT.labels(mode="llm", outcome="llm_failed").observe(time.time() - t0)
        return take

    _cache_set_order(query, take, mode="llm", order=order)

    RERANK_CALLS.labels(mode="llm", outcome="llm_ok").inc()
    RERANK_LAT.labels(mode="llm", outcome="llm_ok").observe(time.time() - t0)

    pos = {cid: i for i, cid in enumerate(order)}
    ranked = sorted(take, key=lambda x: pos.get(str(x.get("chunk_id")), 10**9))

    # Append leftovers (should be rare)
    ranked_ids = {str(x.get("chunk_id")) for x in ranked}
    for x in take:
        if str(x.get("chunk_id")) not in ranked_ids:
            ranked.append(x)
    return ranked


def rerank(
    query: str,
    results: List[Dict[str, Any]],
    *,
    enabled: Optional[bool] = None,
    mode: Optional[str] = None,
    topn: Optional[int] = None,
    force_llm: bool = False,
) -> Dict[str, Any]:
    """Rerank results.

    - enabled/mode/topn can be overridden per call.
    - force_llm bypasses gating (useful for /chat).
    - Always has a heuristic fallback.
    """
    if enabled is None:
        enabled = env_bool("RERANK_ENABLED", "false")
    if not enabled:
        RERANK_CALLS.labels(mode="disabled", outcome="disabled").inc()
        # Strip internal fields even when rerank is disabled
        for it in results:
            if it.get("type") == "chunk" and "rerank_snippet" in it:
                it.pop("rerank_snippet", None)
        return {"mode": "disabled", "results": results}

    mode = (mode or os.getenv("RERANK_MODE", "heuristic")).strip().lower()
    topn = int(topn or os.getenv("RERANK_TOPN", "20"))

    docs = [x for x in results if x.get("type") == "doc"]
    chunks = [x for x in results if x.get("type") == "chunk"]

    if mode == "llm" and (not _llm_available() or not _should_use_llm(query, chunks, force=force_llm)):
        RERANK_CALLS.labels(mode="llm", outcome="gated_to_heuristic").inc()
        mode = "heuristic"

    if mode == "llm":
        reranked = llm_rerank(query, chunks, topn=topn)
    else:
        RERANK_CALLS.labels(mode="heuristic", outcome="ok").inc()
        reranked = heuristic_rerank(query, chunks)

    out_results = docs + reranked
    # Strip internal fields
    for it in out_results:
        if it.get("type") == "chunk" and "rerank_snippet" in it:
            it.pop("rerank_snippet", None)
    return {"mode": mode, "results": out_results}
