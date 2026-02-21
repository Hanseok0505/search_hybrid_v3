from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from src.common.config import env_bool
from src.common.redis_cache import cache
from src.llm.gateway import gateway


_RX_CITE = re.compile(r"\[C\d+\]")
_RX_HEADING = re.compile(r"^\s{0,3}(#+\s+|[0-9]+\.\s+|[가-힣A-Za-z0-9].{0,12}:)\s*")
_RX_BULLET = re.compile(r"^\s*[-*•]\s+")
_RX_CODEBLOCK = re.compile(r"```[\s\S]*?```", re.MULTILINE)


def _hash(s: str) -> str:
    return hashlib.sha256((s or "").encode("utf-8")).hexdigest()


def _is_exempt_line(line: str) -> bool:
    l = (line or "").strip()
    if not l:
        return True
    # Code fences / table-only lines: not factual claims.
    if l.startswith("```") or l.startswith("|"):
        return True
    # Pure headings or separators
    if l in {"---", "—", "–"}:
        return True
    if _RX_HEADING.match(l) and len(l) < 40:
        return True
    # Explicitly unknown / verification statements should not be forced to cite.
    if any(k in l for k in ["확인 불가", "확인 필요", "근거 없음", "자료 없음", "추정"]):
        return True
    # Pure recommendations/actions are not factual claims.
    if any(l.startswith(p) for p in ["다음 액션", "권장", "제안", "추천", "검토", "TODO"]):
        return True
    return False


def claim_citation_stats(answer: str) -> Dict[str, Any]:
    """Compute a cheap citation-coverage stat at 'claim line' granularity."""
    ans = answer or ""
    # Remove code blocks for analysis
    ans_wo_code = _RX_CODEBLOCK.sub("", ans)
    lines = [ln.rstrip() for ln in ans_wo_code.splitlines()]
    claim_lines = []
    uncited = []
    for ln in lines:
        if _is_exempt_line(ln):
            continue
        # Skip very short lines
        if len(ln.strip()) < 12:
            continue
        claim_lines.append(ln)
        if not _RX_CITE.search(ln):
            uncited.append(ln)
    total = len(claim_lines)
    missing = len(uncited)
    coverage = 1.0 if total == 0 else max(0.0, float(total - missing) / float(total))
    return {
        "claim_lines_total": total,
        "claim_lines_missing_citation": missing,
        "claim_lines_coverage": round(coverage, 4),
        "uncited_sample": uncited[:8],
    }


def needs_claim_citation_enforcement(stats: Dict[str, Any], *, intent: str | None = None) -> bool:
    """Gate claim-level citation enforcement.

    We intentionally keep this conservative to avoid unnecessary extra LLM calls.
    Tunables:
    - CLAIM_CITATION_ENFORCE_MIN_MISSING
    - CLAIM_CITATION_ENFORCE_MIN_COVERAGE
    - CLAIM_CITATION_ENFORCE_MIN_TOTAL_CLAIMS
    - CLAIM_CITATION_ENFORCE_INTENTS (comma-separated)
    """
    if not env_bool("CLAIM_CITATION_ENFORCE_ENABLED", "true"):
        return False

    it = (intent or "").strip().upper()
    intents = (os.getenv("CLAIM_CITATION_ENFORCE_INTENTS") or "").strip()
    if intents:
        allow = {x.strip().upper() for x in intents.split(",") if x.strip()}
        if allow and it and it not in allow:
            return False

    missing = int((stats or {}).get("claim_lines_missing_citation") or 0)
    total = int((stats or {}).get("claim_lines_total") or 0)
    coverage = float((stats or {}).get("claim_lines_coverage") or 0.0)
    if total == 0:
        return False

    try:
        min_total = int(os.getenv("CLAIM_CITATION_ENFORCE_MIN_TOTAL_CLAIMS", "3"))
    except Exception:
        min_total = 3
    if total < max(1, min_total):
        return False

    try:
        min_missing = int(os.getenv("CLAIM_CITATION_ENFORCE_MIN_MISSING", "2"))
    except Exception:
        min_missing = 2
    if missing < max(1, min_missing):
        return False

    try:
        min_cov = float(os.getenv("CLAIM_CITATION_ENFORCE_MIN_COVERAGE", "0.75"))
    except Exception:
        min_cov = 0.75
    min_cov = max(0.0, min(1.0, min_cov))
    # Enforce only if coverage is below threshold.
    if coverage >= min_cov:
        return False

    return True


def enforce_claim_citations(
    *,
    question: str,
    answer: str,
    context: str,
    intent: str | None = None,
    max_tokens: int = 700,
    temperature: float = 0.0,
) -> Tuple[str, Dict[str, Any]]:
    """Use the LLM once to enforce per-line citations. Cached."""
    stats = claim_citation_stats(answer)
    if not needs_claim_citation_enforcement(stats, intent=intent):
        return answer, {"enforced": False, "stats": stats}

    # Cache key: question + answer hash + context hash (context already short)
    cache_key = {"q": _hash(question), "a": _hash(answer), "c": _hash(context), "v": 1}
    cached = cache.get("cite_enforce", cache_key)
    if isinstance(cached, dict) and isinstance(cached.get("answer"), str):
        return str(cached["answer"]), {"enforced": True, "cached": True, "stats": stats}

    # Build a tight prompt; show only a small sample of missing lines.
    missing_lines = stats.get("uncited_sample") or []
    missing_txt = "\n".join([f"- {x}" for x in missing_lines])[:800]

    sys = (
        "You are a strict editor for an enterprise construction assistant.\n"
        "Goal: Ensure every factual claim sentence or bullet line has at least one citation like [C1].\n"
        "Rules:\n"
        "- Use ONLY citations that exist in the provided context blocks.\n"
        "- Do NOT add new facts. If unsupported, rewrite that line to '확인 불가' or remove it.\n"
        "- Keep the same overall structure but add/adjust citations.\n"
        "- Output the revised answer text only.\n"
    )

    user = (
        "Question:\n"
        f"{question}\n\n"
        "Context blocks (cite as [C#]):\n"
        f"{context}\n\n"
        "Draft answer:\n"
        f"{answer}\n\n"
        "Lines likely missing citations (sample):\n"
        f"{missing_txt}\n\n"
        "Rewrite the answer so that every factual claim line includes at least one [C#].\n"
    )

    resp = gateway.chat_text(
        [
            {"role": "system", "content": sys},
            {"role": "user", "content": user},
        ],
        max_tokens=int(max_tokens),
        temperature=float(temperature),
    )
    fixed = (resp.text or "").strip()
    # Keep short-ish safety cap
    if len(fixed) < 50:
        fixed = answer

    cache.set("cite_enforce", cache_key, {"answer": fixed}, ttl=int(os.getenv("CACHE_TTL_CITE_ENFORCE", "600")))
    return fixed, {"enforced": True, "cached": False, "stats_before": stats, "stats_after": claim_citation_stats(fixed)}
