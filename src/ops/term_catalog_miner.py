from __future__ import annotations

"""Non-LLM term-catalog mining from query logs.

Goal
----
Provide *operator-friendly* suggestions to enrich `config/term_catalog.yaml`.

Constraints
-----------
- No LLM calls.
- No SQLite.
- Reads masked queries from Redis Streams (QUERY_LOG_STREAM).

Heuristic
---------
If a query contains a known synonym for a canonical term (via term_catalog.detect_hints),
then other rare/uppercase tokens that co-occur in the same query may be candidate synonyms.
We only attribute candidates when the canonical is unambiguous for that dimension (len == 1)
so the suggestions stay relatively clean.

Outputs
-------
- suggestions: {dim: {canonical: {token: count}}}
- examples:    {dim: {canonical: {token: [example_query, ...]}}}
"""

import os
import re
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Tuple

from src.common.config import env
from src.common.term_catalog import detect_hints

try:
    import redis  # type: ignore
except Exception:
    redis = None


# token extraction: keep it simple and robust
# - Uppercase abbreviations: HSE, QAQC, MEP, etc.
# - Mixed tokens with hyphen/slash: SITE-A, M/E
# - Korean tokens (2+ chars)
_RX_TOKENS = re.compile(r"[A-Za-z][A-Za-z0-9&/._+-]{1,14}|[가-힣]{2,8}")


def connect_redis():
    if redis is None:
        return None
    try:
        return redis.from_url(env("REDIS_URL", "redis://localhost:6379/0"))
    except Exception:
        return None


def mine_queries_from_stream(r, stream: str, max_items: int = 5000) -> List[str]:
    if r is None:
        return []
    try:
        rows = r.xrevrange(stream, count=int(max_items))
    except Exception:
        return []
    out: List[str] = []
    for _id, data in rows:
        try:
            q = data.get(b"query") or data.get("query")
            if isinstance(q, bytes):
                q = q.decode("utf-8", errors="ignore")
            q = str(q or "").strip()
            if q:
                out.append(q)
        except Exception:
            continue
    return out


def _stopwords() -> set:
    # Very small stoplist (Korean + English). Keep minimal to avoid false negatives.
    return {
        "문서",
        "자료",
        "검색",
        "찾아",
        "요약",
        "정리",
        "해줘",
        "주세요",
        "관련",
        "이번",
        "왜",
        "어떻게",
        "what",
        "how",
        "please",
        "doc",
        "docs",
        "search",
        "summary",
    }


def extract_candidate_tokens(q: str) -> List[str]:
    if not q:
        return []
    toks = []
    stop = _stopwords()
    for m in _RX_TOKENS.findall(q):
        t = str(m).strip()
        if not t:
            continue
        if t.startswith("[") and t.endswith("]"):
            # [email], [phone], [num] placeholders
            continue
        if t.isdigit():
            continue
        if len(t) < 2:
            continue
        if t.lower() in stop:
            continue
        toks.append(t)
    # de-dup preserve order
    seen = set()
    out = []
    for t in toks:
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


def build_known_token_set(term_catalog_path: str) -> Dict[str, Dict[str, set]]:
    """Build known synonym token set per dim/canonical.

    Returns {dim: {canonical: set(normalized_strings)}}

    This is used to avoid suggesting already-known synonyms.
    """
    import yaml

    if not term_catalog_path or not os.path.exists(term_catalog_path):
        return {}
    with open(term_catalog_path, "r", encoding="utf-8") as f:
        cat = yaml.safe_load(f) or {}

    norm_re = re.compile(r"[\s\-_/\\()\[\]{}<>.,:;|]+")

    def norm(s: str) -> str:
        s = str(s or "").strip().lower()
        if not s:
            return ""
        return norm_re.sub("", s)

    out: Dict[str, Dict[str, set]] = {}
    for dim in ["departments", "sites", "trades"]:
        out[dim] = {}
        raw = cat.get(dim) or {}
        if not isinstance(raw, dict):
            continue
        for canon, meta in raw.items():
            c = str(canon or "").strip()
            if not c:
                continue
            m = meta if isinstance(meta, dict) else {}
            label = str(m.get("label") or "").strip()
            syns = m.get("synonyms") or []
            if isinstance(syns, str):
                syns = [syns]
            if not isinstance(syns, list):
                syns = []
            known = set()
            known.add(norm(c))
            if label:
                known.add(norm(label))
            for s in syns:
                ss = str(s or "").strip()
                if ss:
                    known.add(norm(ss))
            out[dim][c] = known
    return out


def mine_term_catalog_suggestions(
    queries: List[str],
    *,
    term_catalog_path: str,
    min_count: int = 3,
    topk: int = 12,
    max_examples: int = 3,
) -> Tuple[Dict[str, Dict[str, Dict[str, int]]], Dict[str, Dict[str, Dict[str, List[str]]]]]:
    """Return (suggestions, examples)."""

    known = build_known_token_set(term_catalog_path)

    # suggestions[dim][canonical] -> Counter(token)
    counters: Dict[str, Dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    examples: Dict[str, Dict[str, Dict[str, List[str]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))

    for q in queries:
        hints = detect_hints(q)
        tokens = extract_candidate_tokens(q)
        if not tokens:
            continue

        for dim in ["departments", "sites", "trades"]:
            cands = (hints.get(dim) or [])
            if len(cands) != 1:
                continue
            canon = str(cands[0] or "").strip()
            if not canon:
                continue

            known_norm = known.get(dim, {}).get(canon, set())
            for tok in tokens:
                # skip tokens already known as synonyms
                nk = re.sub(r"[\s\-_/\\()\[\]{}<>.,:;|]+", "", tok.strip().lower())
                if nk in known_norm:
                    continue
                # heuristics: prioritize abbreviations + short tokens
                if tok.isupper() and 2 <= len(tok) <= 8:
                    counters[dim][canon][tok] += 2
                else:
                    counters[dim][canon][tok] += 1

                exs = examples[dim][canon][tok]
                if len(exs) < max_examples:
                    exs.append(q[:180])

    # finalize
    suggestions: Dict[str, Dict[str, Dict[str, int]]] = {}
    examples_out: Dict[str, Dict[str, Dict[str, List[str]]]] = {}

    for dim, by_canon in counters.items():
        suggestions[dim] = {}
        examples_out[dim] = {}
        for canon, cnt in by_canon.items():
            items = [(t, c) for t, c in cnt.items() if c >= min_count]
            items.sort(key=lambda x: x[1], reverse=True)
            items = items[:topk]
            if not items:
                continue
            suggestions[dim][canon] = {t: int(c) for t, c in items}
            examples_out[dim][canon] = {t: examples[dim][canon][t] for t, _ in items}

    return suggestions, examples_out


def mine_unmapped_tokens(queries: List[str], *, min_count: int = 8, topk: int = 30) -> List[Tuple[str, int]]:
    """Tokens that appear frequently but do not map to any known dept/site/trade hints."""
    cnt = Counter()
    for q in queries:
        hints = detect_hints(q)
        if (hints.get("departments") or []) or (hints.get("sites") or []) or (hints.get("trades") or []):
            continue
        for tok in extract_candidate_tokens(q):
            # prefer abbreviations
            bonus = 0
            if tok.isupper() and 2 <= len(tok) <= 8:
                bonus = 2
            cnt[tok] += 1 + bonus

    items = [(t, c) for t, c in cnt.items() if c >= min_count]
    items.sort(key=lambda x: x[1], reverse=True)
    return [(t, int(c)) for t, c in items[:topk]]
