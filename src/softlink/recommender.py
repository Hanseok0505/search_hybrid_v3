import time
from collections import defaultdict
from typing import List, Tuple, Optional

from src.llm.client import chat_completion, extract_text
from src.softlink.prompts import build_softlink_prompt, parse_softlink_json
from src.softlink.policy import (
    max_per_label,
    evidence_required,
    max_evidence_per_suggestion,
    evidence_require_offset,
    evidence_min_offset_ratio,
)
from src.softlink.evidence_locator import locate_span
from src.common.config import env

def cap_by_label(suggestions: list[dict], project_id: str | None = None) -> list[dict]:
    # label별 상위 N개만 유지(충돌/중복 방지)
    out = []
    by = defaultdict(list)
    for s in suggestions:
        by[s["label"]].append(s)
    for lbl, lst in by.items():
        n = max_per_label(lbl, project_id=project_id)
        lst.sort(key=lambda x: x["confidence"], reverse=True)
        out.extend(lst[:n])
    return out

def _clamp01(x: float) -> float:
    try:
        v = float(x)
    except Exception:
        return 0.0
    if v < 0:
        return 0.0
    if v > 1:
        return 1.0
    return v

def _normalize_spans(raw) -> List[str]:
    spans: List[str] = []
    if raw is None:
        return spans
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, list):
        for it in raw:
            if not it:
                continue
            if isinstance(it, str):
                spans.append(it.strip())
            elif isinstance(it, dict) and "span" in it:
                spans.append(str(it.get("span") or "").strip())
    # de-dup preserve order
    out=[]
    seen=set()
    for s in spans:
        if not s:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out

def _locate_multi(body: str, spans: List[str]) -> Tuple[List[str], List[Optional[int]], List[Optional[int]]]:
    ev_spans=[]
    starts=[]
    ends=[]
    for sp in spans:
        off = locate_span(body, sp)
        if off is None:
            continue
        ev_spans.append(sp)
        starts.append(int(off[0]))
        ends.append(int(off[1]))
    return ev_spans, starts, ends

def recommend_softlinks(doc: dict, candidates: list[dict], model_name: str):
    min_conf = float(env("SOFTLINK_MIN_CONF", "0.72"))
    body = doc.get("body", "") or ""

    # allowed set prevents hallucinated label/key
    allowed = {(c.get("label"), c.get("key")) for c in (candidates or []) if c.get("label") and c.get("key")}

    msgs = build_softlink_prompt(doc, candidates)
    resp = chat_completion(msgs, max_tokens=750, temperature=0.0)
    text = extract_text(resp)
    sugg = parse_softlink_json(text)

    doc_type = (doc.get("doc_type") or "")
    project_id = doc.get("project_id")

    out = []
    for s in sugg:
        try:
            label = str(s.get("label", "")).strip()
            key = str(s.get("key", "")).strip()
            if (label, key) not in allowed:
                continue

            conf = _clamp01(s.get("confidence", 0))
            if conf < min_conf:
                continue

            why = (s.get("why", "") or "")[:500]

            # Accept both evidence_spans (new) and evidence_span (legacy)
            raw_spans = s.get("evidence_spans")
            if not raw_spans:
                raw_spans = s.get("evidence_span")
            spans = _normalize_spans(raw_spans)
            spans = spans[:max_evidence_per_suggestion(label, project_id=project_id)]

            # locate offsets for all spans found in body
            ev_spans, starts, ends = _locate_multi(body, spans)

            # fallback: use key as evidence if spans were unusable, but only if key exists in body
            if not ev_spans and key:
                k_off = locate_span(body, key)
                if k_off is not None:
                    ev_spans = [key]
                    starts = [int(k_off[0])]
                    ends = [int(k_off[1])]

            # Evidence gating
            if evidence_required(label, project_id=project_id) and not ev_spans:
                continue
            if evidence_require_offset(label, project_id=project_id) and (not starts or starts[0] is None):
                continue

            # Ratio gating: found_count / requested_count >= min_ratio (when requested_count>0)
            min_ratio = evidence_min_offset_ratio(label, project_id=project_id)
            if spans and min_ratio > 0:
                found_ratio = (len(ev_spans) / max(1, len(spans)))
                if found_ratio + 1e-9 < min_ratio:
                    continue

            ev0 = ev_spans[0] if ev_spans else ""
            es0 = starts[0] if starts else None
            ee0 = ends[0] if ends else None

            out.append({
                "label": label,
                "key": key,
                "confidence": conf,
                "why": why,
                # multi evidence
                "evidence_spans": [x[:500] for x in ev_spans],
                "evidence_starts": starts,
                "evidence_ends": ends,
                # legacy fields (primary evidence)
                "evidence_span": ev0[:500] if ev0 else "",
                "evidence_start": es0,
                "evidence_end": ee0,
                "model": model_name,
                "created_at": int(time.time()),
                "doc_type": doc_type
            })
        except Exception:
            continue

    out = cap_by_label(out, project_id=project_id)
    return out
