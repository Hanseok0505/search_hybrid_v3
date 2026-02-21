from __future__ import annotations

import os
from typing import Tuple, List, Dict, Any, Optional

from src.common.config import env_bool
from src.search.code_extract import extract_codes


def _trunc(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else (s[: n - 1] + "…")


def _norm_section(sec: str) -> str:
    s = (sec or "").strip()
    if not s:
        return "_"
    s = s.replace(":", " ").replace("/", " ").replace("|", " ")
    return (s.split()[0] if s.split() else s)[:24].lower()


def _merge_adjacent_chunks(chunks: List[Dict[str, Any]], gap: int = 120, max_chars: int = 1200) -> List[Dict[str, Any]]:
    """Merge adjacent chunks from same doc to improve coherence (no extra ES calls).

    We only merge when:
    - same doc_id
    - offsets are present and near-contiguous (start - prev_end <= gap)
    - combined excerpt stays within max_chars

    Output chunk:
    - chunk_id: first chunk_id
    - merged_chunk_ids: list of chunk_ids included
    - chunk_offset_start/end: min/max range
    """
    if not chunks:
        return []
    # group by doc_id
    by_doc: Dict[str, List[Dict[str, Any]]] = {}
    for c in chunks:
        by_doc.setdefault(str(c.get("doc_id") or ""), []).append(c)

    out: List[Dict[str, Any]] = []
    for did, items in by_doc.items():
        items2 = sorted(items, key=lambda x: int(x.get("chunk_offset_start") or 10**12))
        cur: Optional[Dict[str, Any]] = None
        for it in items2:
            s0 = it.get("chunk_offset_start")
            e0 = it.get("chunk_offset_end")
            if cur is None:
                cur = dict(it)
                cur["merged_chunk_ids"] = [it.get("chunk_id")]
                continue

            s1 = s0 if isinstance(s0, int) else None
            e1 = e0 if isinstance(e0, int) else None
            cs = cur.get("chunk_offset_start")
            ce = cur.get("chunk_offset_end")
            cs_i = cs if isinstance(cs, int) else None
            ce_i = ce if isinstance(ce, int) else None

            can_merge = False
            if s1 is not None and ce_i is not None:
                if s1 - ce_i <= gap:
                    can_merge = True

            combined = (cur.get("snippet") or "") + "\n\n" + (it.get("snippet") or "")
            if can_merge and len(combined) <= max_chars:
                cur["snippet"] = combined
                cur["chunk_offset_start"] = cs_i if cs_i is not None else s1
                cur["chunk_offset_end"] = max([x for x in [ce_i, e1] if x is not None] or [ce_i or 0])
                cur["merged_chunk_ids"] = (cur.get("merged_chunk_ids") or []) + [it.get("chunk_id")]
                # keep best fused_score among merged
                try:
                    cur["fused_score"] = max(float(cur.get("fused_score") or 0.0), float(it.get("fused_score") or 0.0))
                except Exception:
                    pass
            else:
                out.append(cur)
                cur = dict(it)
                cur["merged_chunk_ids"] = [it.get("chunk_id")]
        if cur is not None:
            out.append(cur)

    # keep original global order bias by fused_score when present
    out.sort(key=lambda x: float(x.get("fused_score") or 0.0), reverse=True)
    return out


def _graph_blocks(graph: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Convert graph context to small citation blocks."""
    if not graph or not graph.get("used"):
        return []
    ctx = graph.get("context") or {}
    blocks: List[Dict[str, Any]] = []

    # Block 1: top entities + added docs
    ents = ctx.get("top_entities") or []
    rel = ctx.get("related_docs") or []
    codes = ctx.get("codes") or []
    added = ctx.get("added_doc_ids") or []

    ent_lines = []
    for e in ents[:12]:
        ent_lines.append(f"- {e.get('label')}:{e.get('key')} (freq={e.get('freq')})")
    rel_lines = []
    for r in rel[:8]:
        rel_lines.append(f"- DOC {r.get('doc_id')} (shared={r.get('shared_cnt')}) via {', '.join((r.get('shared_entities') or [])[:3])}")

    excerpt = ""
    if codes:
        excerpt += f"query_codes: {codes[:6]}\n"
    if ent_lines:
        excerpt += "top_entities:\n" + "\n".join(ent_lines) + "\n"
    if rel_lines:
        excerpt += "related_docs:\n" + "\n".join(rel_lines) + "\n"
    if added:
        excerpt += f"added_doc_ids(sample): {added[:12]}\n"

    if excerpt.strip():
        blocks.append(
            {
                "type": "graph",
                "graph_kind": "summary",
                "title": "GRAPH: shared-entity expansion summary",
                "snippet": excerpt.strip(),
            }
        )

    # Block 1.5: 2-hop path examples (seed_doc -> entity -> related_doc)
    paths = ctx.get("path_examples") or []
    if paths:
        lines = []
        for p in paths[:8]:
            rd = p.get("doc_id")
            exs = p.get("examples") or []
            for ex in exs[:3]:
                sd = ex.get("seed_doc")
                ent = ex.get("entity")
                if sd and ent and rd:
                    lines.append(f"- {sd} ↔ ({ent}) ↔ {rd}")
        if lines:
            blocks.append(
                {
                    "type": "graph",
                    "graph_kind": "why_related",
                    "title": "GRAPH: why-related (2-hop paths via shared entities)",
                    "snippet": "\n".join(lines)[:1400],
                }
            )

    # Block 2: neighborhoods for explicit codes (if any)
    nbs = ctx.get("code_neighborhoods") or []
    if nbs:
        lines = []
        for nb in nbs[:3]:
            lines.append(f"- code {nb.get('code')}")
            if nb.get("docs"):
                lines.append(f"  docs: {(nb.get('docs') or [])[:10]}")
            if nb.get("entities"):
                lines.append(f"  entities(sample): {(nb.get('entities') or [])[:12]}")
        blocks.append(
            {
                "type": "graph",
                "graph_kind": "code_neighborhood",
                "title": "GRAPH: code neighborhood (docs + connected entities)",
                "snippet": "\n".join(lines)[:1400],
            }
        )

    return blocks


def build_cited_context_with_map(
    results,
    max_items: int = 8,
    max_snippet_chars: int = 650,
    *,
    graph: Optional[Dict[str, Any]] = None,
    intent: Optional[str] = None,
    query: Optional[str] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Build a compact, citation-friendly context for LLM answering.

    Notes
    - We never pass full raw documents; we pass short summaries/excerpts only.
    - Each block starts with [C#] so the model can cite precisely.
    - We can optionally add KG-derived blocks as additional evidence.
    """
    results = results or []
    docs = [r for r in results if r.get("type") == "doc"]
    chunks = [r for r in results if r.get("type") == "chunk"]

    # Merge adjacent chunks (coherence) without extra retrieval
    if env_bool("CHAT_CONTEXT_MERGE_ENABLED", "true"):
        gap = int(os.getenv("CHAT_CONTEXT_MERGE_GAP", "120"))
        max_chars = int(os.getenv("CHAT_CONTEXT_MERGE_MAX_CHARS", str(max_snippet_chars * 2)))
        chunks = _merge_adjacent_chunks(chunks, gap=gap, max_chars=max_chars)

    # Intent-aware chunk picking (quality without extra retrieval)
    intent_u = (intent or "").upper()
    q_codes = extract_codes(query or "") if query else []

    max_per_section_default = int(os.getenv("CHAT_CONTEXT_MAX_PER_SECTION", "3"))
    if intent_u == "CODE_LOOKUP":
        # For code lookups, allow more from the same section (codes often cluster)
        max_per_section = int(os.getenv("CHAT_CONTEXT_MAX_PER_SECTION_CODE", str(max(4, max_per_section_default * 2))))
    else:
        max_per_section = max_per_section_default

    def _chunk_priority(ch: Dict[str, Any]) -> float:
        base = float(ch.get("feature_score") or ch.get("fused_score") or 0.0)
        bonus = 0.0
        # Prefer table chunks for BOQ/cost/quantity style queries
        if table_need and bool(ch.get("is_table")):
            bonus += 0.6
        if intent_u != "CODE_LOOKUP":
            # Mild preference for section matches & graph overlaps if provided
            bonus += 0.15 * float(ch.get("section_match") or 0)
            bonus += 0.10 * float(min(int(ch.get("kg_overlap") or 0), 4))
            bonus += 0.15 * float(ch.get("doc_type_match") or 0)
            return base + bonus
        hay = " ".join([
            str(ch.get("title") or ""),
            str(ch.get("section") or ""),
            str(ch.get("snippet") or ""),
        ])
        dm = (ch.get("doc_meta") or {}) if isinstance(ch.get("doc_meta"), dict) else {}
        refs = dm.get("refs") or {}
        sigs = dm.get("signals") or []
        hay2 = hay + " " + str(refs) + " " + str(sigs)
        for c in q_codes[:6]:
            if c and c in hay2:
                bonus += 1.6
        # Prefer chunks whose doc meta carries structured refs/signals
        if any((refs or {}).get(k) for k in ["drawing_no", "co_no", "ncr_no", "rfi_no", "activity_id"]):
            bonus += 0.4
        if sigs:
            bonus += 0.3
        return base + bonus

    chunks_sorted = sorted(chunks, key=_chunk_priority, reverse=True)

    # Section diversity cap (helps synthesis questions)
    picked_chunks: List[Dict[str, Any]] = []
    sec_cnt: Dict[str, int] = {}
    for ch in chunks_sorted:
        sec = _norm_section(str(ch.get("section") or ""))
        sec_cnt.setdefault(sec, 0)
        if sec_cnt[sec] >= max_per_section:
            continue
        sec_cnt[sec] += 1
        picked_chunks.append(ch)

    graph_blocks = _graph_blocks(graph or {})
    max_graph_blocks = int(os.getenv("CHAT_CONTEXT_MAX_GRAPH_BLOCKS", "2"))
    graph_blocks = graph_blocks[: max(0, max_graph_blocks)]

    # Allocate slots: docs + graph blocks + chunks (intent-aware)
    items: List[Dict[str, Any]] = []
    if intent_u in ("EXPLAIN_SUMMARY", "RELATION_IMPACT", "CODE_LOOKUP"):
        doc_slots = min(2, len(docs))
    else:
        doc_slots = min(1, len(docs))
    items.extend(docs[:doc_slots])

    remaining = max(0, max_items - len(items))
    reserve_graph = 0
    if graph_blocks and remaining > 0:
        if intent_u == "RELATION_IMPACT":
            reserve_graph = min(len(graph_blocks), min(max_graph_blocks, remaining))
        elif intent_u in ("EXPLAIN_SUMMARY", "CODE_LOOKUP"):
            reserve_graph = min(len(graph_blocks), 1 if remaining > 0 else 0)
        else:
            reserve_graph = min(len(graph_blocks), max(0, remaining // 3))

    reserve_graph = min(reserve_graph, remaining)
    chunk_slots = max(0, remaining - reserve_graph)

    # For relation/impact queries, include graph evidence early.
    if intent_u == "RELATION_IMPACT":
        items.extend(graph_blocks[:reserve_graph])
        items.extend(picked_chunks[:chunk_slots])
    else:
        items.extend(picked_chunks[:chunk_slots])
        items.extend(graph_blocks[:reserve_graph])

    # If still space (rare), fill with more chunks
    remaining2 = max(0, max_items - len(items))
    if remaining2 > 0:
        more = [c for c in picked_chunks if c not in items]
        items.extend(more[:remaining2])

    lines: List[str] = []
    cmap: List[Dict[str, Any]] = []

    for i, r in enumerate(items[:max_items], start=1):
        label = f"C{i}"

        if r.get("type") == "doc":
            doc_id = r.get("doc_id")
            title = _trunc(r.get("title", "") or "", 140)
            doc_type = (r.get("doc_meta", {}) or {}).get("doc_type") or r.get("doc_type") or ""
            taxonomy = (r.get("doc_meta", {}) or {}).get("taxonomy") or r.get("taxonomy") or ""
            refs = (r.get("doc_meta", {}) or {}).get("refs") or r.get("refs") or {}
            tags = (r.get("doc_meta", {}) or {}).get("tags") or r.get("tags") or []

            # Keep refs compact: only include known keys, omit empties
            ref_keys = ["drawing_no", "co_no", "ncr_no", "rfi_no", "activity_id"]
            ref_compact = {k: refs.get(k) for k in ref_keys if refs.get(k)}
            lines.append(
                f"[{label}] DOC {doc_id} | {doc_type} | {title}\n"
                f"- taxonomy: {taxonomy}\n"
                f"- refs: {ref_compact}\n"
                f"- tags: {tags[:8]}\n"
                f"- summary: {_trunc(r.get('summary', '') or '', 420)}"
            )
            cmap.append(
                {
                    "label": label,
                    "type": "doc",
                    "doc_id": doc_id,
                    "title": r.get("title"),
                    "doc_type": doc_type,
                    "taxonomy": taxonomy,
                    "security_level": r.get("security_level"),
                }
            )
        elif r.get("type") == "graph":
            title = _trunc(r.get("title", "") or "", 140)
            excerpt = _trunc(r.get("snippet", "") or "", 1400)
            lines.append(
                f"[{label}] GRAPH | {title}\n"
                f"- excerpt: {excerpt}"
            )
            cmap.append(
                {
                    "label": label,
                    "type": "graph",
                    "graph_kind": r.get("graph_kind"),
                    "title": r.get("title"),
                }
            )
        else:
            doc_id = r.get("doc_id")
            chunk_id = r.get("chunk_id")
            title = _trunc(r.get("title", "") or "", 140)
            section = _trunc(r.get("section", "") or "", 100)
            snippet = _trunc(r.get("snippet", "") or "", max_snippet_chars)
            if bool(r.get("is_table")) and snippet.strip().startswith("|"):
                # Table excerpt without an explicit caption line: add a minimal caption
                cap = section or title or "표"
                snippet = f"{cap} (표)\n" + snippet
            merged = r.get("merged_chunk_ids") if isinstance(r.get("merged_chunk_ids"), list) else None
            merged_note = f" (merged {len(merged)} chunks)" if merged and len(merged) > 1 else ""

            lines.append(
                f"[{label}] CHUNK {chunk_id} (DOC {doc_id}){merged_note} | {title}\n"
                f"- section: {section}\n"
                f"- excerpt: {snippet}"
            )
            cmap.append(
                {
                    "label": label,
                    "type": "chunk",
                    "doc_id": doc_id,
                    "chunk_id": chunk_id,
                    "merged_chunk_ids": merged,
                    "title": r.get("title"),
                    "section": r.get("section"),
                    "security_level": r.get("security_level"),
                    "chunk_offset_start": r.get("chunk_offset_start"),
                    "chunk_offset_end": r.get("chunk_offset_end"),
                }
            )
    return "\n\n".join(lines), cmap


def build_cited_context(results, max_items: int = 8) -> str:
    ctx, _ = build_cited_context_with_map(results, max_items=max_items)
    return ctx


def system_prompt() -> str:
    return (
        "You are a construction project assistant for enterprise document search.\n"
        "You must answer ONLY using the provided context blocks.\n"
        "Rules:\n"
        "- Default language is Korean unless the user uses English.\n"
        "- Do NOT reproduce raw full document text. Paraphrase; short quotes only if necessary (<=1 sentence).\n"
        "- Every factual claim MUST include at least one citation tag like [C1] or [C2].\n"
        "- If the context does not support the answer, say you don't know and suggest what to search next.\n"
    )


def user_prompt(user_query: str, context: str, policy_note: str = "", want_followups: bool = True, intent: Optional[str] = None) -> str:
    """Build a user prompt that encourages evidence-centered, usable answers."""
    followups = (
        "\n\n마지막에 '추가로 확인하면 좋은 질문' 3개를 제안해줘. (각 질문은 한 줄)\n" if want_followups else ""
    )

    # Intent-specific guide (minimal tokens, high usefulness)
    intent_guide = ""
    if intent == "CODE_LOOKUP":
        intent_guide = (
            "\n[형식 가이드 - 코드/식별자 조회]\n"
            "- 질문에 등장한 코드(CO/NCR/RFI/DWG/ACT 등)를 먼저 추출해 목록/표로 정리해.\n"
            "- 각 코드별로: (1) 의미/상태 (2) 영향/이슈 (3) 대책/조치 (4) 관련 문서/근거([C#])를 제시해.\n"
        )
    elif intent == "EXPLAIN_SUMMARY":
        intent_guide = (
            "\n[형식 가이드 - 요약/분석]\n"
            "- 결론/요약 → 원인 → 영향 → 대책/조치 → 리스크/이슈 → 다음 액션 순서로.\n"
            "- 관계/영향/추적 질문이면 GRAPH 블록도 활용해 관계를 설명하되, 반드시 [C#]로 인용해.\n"
        )
    else:
        intent_guide = (
            "\n[형식 가이드]\n"
            "- 핵심 요약 후, 필요한 경우 근거 문서/코드/키워드와 다음 액션을 제시해.\n"
        )

    return (
        f"사용자 질문:\n{user_query}\n\n"
        f"아래는 검색/그래프 확장으로 확보된 근거(컨텍스트)야. 각 블록은 [C#] 라벨이 있어.\n\n"
        f"{context}\n\n"
        f"요구사항:\n"
        f"1) 답변은 반드시 근거 기반으로 작성하고, 문장/항목마다 [C#]를 붙여.\n"
        f"2) 원문 전체를 재현하지 말고 요약/재구성해.\n"
        f"3) 가능하면 '결론/요약 → 상세(원인/영향/대책/조치) → 관련 문서/코드/키워드 → 다음 액션' 순서로 작성해.\n"
        f"4) 근거가 부족하면 '확인 불가'라고 명시하고, 어떤 추가 자료가 필요할지 말해.\n"
        f"{intent_guide}"
        f"{policy_note}"
        f"{followups}"
    )
