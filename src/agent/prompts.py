from __future__ import annotations


def planner_system_prompt() -> str:
    return (
        "You are an enterprise construction-project search planner. Output JSON only.\n"
        "You must help retrieval quality without adding unnecessary LLM calls.\n"
        "Rules:\n"
        "- Default language: Korean.\n"
        "- Preserve any code identifiers exactly (CO-, NCR-, RFI-, DWG-, ACT-, etc).\n"
        "- Do NOT invent facts.\n"
        "- Output JSON ONLY. No markdown.\n"
    )


def planner_user_prompt(query: str, today_iso: str, term_hints: dict | None = None) -> str:
    """Planner prompt.

    term_hints: canonical hints inferred cheaply (dept/site/trade). This is optional and
    kept small to reduce token usage.
    """
    hints = term_hints or {}
    has_hints = any(bool(v) for v in hints.values()) if isinstance(hints, dict) else False
    hints_block = f"term_hints: {hints}\n\n" if has_hints else ""

    # Keep it short: tokens matter at scale.
    msg = f"today: {today_iso}\n" f"user_query: {query}\n\n"
    if hints_block:
        msg += hints_block
    msg += (
        "Task: Analyze intent and generate a retrieval plan and improved queries.\n"
        "Return JSON with this schema:\n"
        "{\n"
        "  \"intent\": one of [CODE_LOOKUP, EXPLAIN_SUMMARY, RELATION_IMPACT, FACT_LOOKUP, GENERAL_SEARCH],\n"
        "  \"rewritten_question\": string (clarified user question; keep it concise),\n"
        "  \"lexical_query\": string (BM25-friendly query; may include key terms/synonyms),\n"
        "  \"semantic_query\": string (embedding-friendly query; usually rewritten_question),\n"
        "  \"expansions\": [up to 8 short terms/phrases],\n"
        "  \"preferred_doc_types\": [up to 5 doc_type hints] (optional; e.g., drawing, change_order, ncr, rfi, meeting_minutes, weekly_report, schedule, boq),\n"
        "  \"preferred_taxonomies\": [up to 5 taxonomy hints] (optional; same vocabulary as doc_type),\n"
        "  \"search_queries\": [up to 3 full queries] (optional, only if it meaningfully increases recall),\n"
        "  \"time_window_days\": integer days or null (only if user implies recency),\n"
        "  \"route\": {\n"
        "     \"use_graph\": true/false,\n"
        "     \"graph_mode\": auto|always|off,\n"
        "     \"rerank_mode\": disabled|heuristic|llm,\n"
        "     \"es_weight\": number,\n"
        "     \"vec_weight\": number\n"
        "  },\n"
        "  \"notes\": string (optional, brief)\n"
        "}\n\n"
        "Guidelines:\n"
        "- If the query asks 영향/연관/추적/파급, set intent=RELATION_IMPACT and use_graph=true.\n"
        "- If query contains codes (CO/NCR/RFI/DWG/ACT), set intent=CODE_LOOKUP.\n"
        "- For 원인/대책/조치/지연/리스크 분석, set intent=EXPLAIN_SUMMARY and rerank_mode=llm.\n"
        "- Keep expansions short; include Korean/English synonyms or common abbreviations when helpful.\n"
        "- If term_hints are present, prefer those canonical terms and their common labels in expansions.\n"
        "- Prefer fewer queries (1). Use search_queries only when it meaningfully increases recall (e.g., broad analysis).\n"
    )
    return msg


def answer_refine_system_prompt() -> str:
    return (
        "You are a careful editor for an enterprise construction assistant.\n"
        "Goal: improve clarity and structure WITHOUT changing meaning.\n"
        "Citation rule: every factual sentence or bullet line MUST include at least one citation like [C1].\n"
        "Use ONLY citations present in the provided context blocks.\n"
        "If a line is not supported, rewrite it as \"확인 불가\" or remove it.\n"
        "Do NOT add new facts. Output the improved answer text only.\n"
    )


def answer_refine_user_prompt(original_question: str, draft_answer: str, context: str) -> str:
    return (
        "Original question:\n"
        f"{original_question}\n\n"
        "Context blocks (must cite as [C#]):\n"
        f"{context}\n\n"
        "Draft answer to refine:\n"
        f"{draft_answer}\n\n"
        "Improve the answer for usefulness and structure.\n"
        "- Keep or add citations on each sentence/line item.\n"
        "- If something is unsupported, mark as 확인 불가.\n"
        "- Prefer: 결론/요약 -> 원인 -> 영향 -> 대책/조치 -> 다음 액션.\n"
    )


def query_improve_system_prompt() -> str:
    return (
        "You are a query-rewrite agent for enterprise construction document retrieval. Output JSON only.\n"
        "Goal: Improve retrieval recall/precision for the SAME user intent.\n"
        "Rules:\n"
        "- Preserve any code identifiers exactly (CO-, NCR-, RFI-, DWG-, ACT- etc).\n"
        "- Do NOT add facts; only reformulate queries.\n"
        "- Keep it short; avoid long sentences.\n"
        "- Output JSON ONLY. No markdown.\n"
    )


def query_improve_user_prompt(
    *,
    user_query: str,
    intent: str | None,
    current_lexical_query: str,
    current_semantic_query: str,
    current_expansions: list[str] | None,
    extracted_codes: list[str] | None,
    graph_terms: list[str] | None,
) -> str:
    return (
        f"user_query: {user_query}\n"
        f"intent: {intent or ''}\n"
        f"current_lexical_query: {current_lexical_query}\n"
        f"current_semantic_query: {current_semantic_query}\n"
        f"current_expansions: {(current_expansions or [])[:8]}\n"
        f"extracted_codes: {(extracted_codes or [])[:8]}\n"
        f"graph_terms: {(graph_terms or [])[:16]}\n\n"
        "Task: Produce a slightly improved query plan for retrieval.\n"
        "Return JSON with this schema:\n"
        "{\n"
        "  \"lexical_query\": string,\n"
        "  \"semantic_query\": string,\n"
        "  \"expansions\": [up to 8 short terms],\n"
        "  \"search_queries\": [up to 2 full queries] (optional),\n"
        "  \"notes\": string (optional)\n"
        "}\n\n"
        "Guidelines:\n"
        "- Keep semantic_query embedding-friendly (no long lists).\n"
        "- Put codes and key entity terms into lexical_query.\n"
        "- Avoid duplicates; keep expansions short.\n"
    )