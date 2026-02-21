from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Set, Tuple


RX_CITE = re.compile(r"\[C(\d+)\]")


def extract_citations(text: str) -> List[str]:
    """Return citation labels like 'C1', 'C2' in order of appearance (deduped)."""
    text = text or ""
    seen: Set[str] = set()
    out: List[str] = []
    for m in RX_CITE.finditer(text):
        lab = f"C{m.group(1)}"
        if lab in seen:
            continue
        seen.add(lab)
        out.append(lab)
    return out


def evidence_stats(answer: str, citation_map: List[Dict[str, Any]] | None) -> Dict[str, Any]:
    """Compute simple evidence/coverage stats (cheap heuristics)."""
    cmap = citation_map or []
    used = extract_citations(answer)
    used_set = set(used)

    total_blocks = len(cmap)
    used_blocks = 0
    used_docs: Set[str] = set()
    ctx_docs: Set[str] = set()

    label_to_doc: Dict[str, str] = {}
    for it in cmap:
        lab = str(it.get("label") or "")
        if not lab:
            continue
        # normalize label "C1" etc
        lab = lab.strip().lstrip("[").rstrip("]")
        did = it.get("doc_id")
        if did:
            label_to_doc[lab] = str(did)
            ctx_docs.add(str(did))

    for lab in used_set:
        if lab in label_to_doc:
            used_docs.add(label_to_doc[lab])

    # count used blocks (including graph blocks)
    for it in cmap:
        lab = str(it.get("label") or "").strip().lstrip("[").rstrip("]")
        if not lab:
            continue
        if lab in used_set:
            used_blocks += 1

    coverage_ratio = (used_blocks / total_blocks) if total_blocks > 0 else 0.0
    doc_coverage_ratio = (len(used_docs) / len(ctx_docs)) if ctx_docs else 0.0

    return {
        "used_citations": used,
        "unique_citations": len(used_set),
        "used_blocks": used_blocks,
        "total_blocks": total_blocks,
        "coverage_ratio": round(coverage_ratio, 4),
        "unique_docs_cited": len(used_docs),
        "unique_docs_in_context": len(ctx_docs),
        "doc_coverage_ratio": round(doc_coverage_ratio, 4),
    }


def needs_retry(stats: Dict[str, Any], *, intent: str | None = None) -> Tuple[bool, str]:
    """Decide whether to run one more retrieval+answer pass.

    Keep this conservative: retry only when evidence is clearly insufficient.
    """
    intent_u = (intent or "").upper()
    min_cites = int(os.getenv("ANSWER_RETRY_MIN_CITES", "2"))
    min_docs = int(os.getenv("ANSWER_RETRY_MIN_DOCS", "2"))
    min_cov = float(os.getenv("ANSWER_RETRY_MIN_COVERAGE", "0.25"))

    if int(stats.get("unique_citations") or 0) < min_cites:
        return True, "few_citations"

    if float(stats.get("coverage_ratio") or 0.0) < min_cov and int(stats.get("total_blocks") or 0) >= 4:
        return True, "low_coverage"

    if intent_u in ("EXPLAIN_SUMMARY", "RELATION_IMPACT"):
        if int(stats.get("unique_docs_cited") or 0) < min_docs:
            return True, "low_doc_diversity"

    return False, "ok"
