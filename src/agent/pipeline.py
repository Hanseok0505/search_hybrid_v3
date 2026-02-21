from __future__ import annotations

import os
from typing import Any, Dict, Optional

from src.agent.planner import plan_query
from src.agent.schemas import QueryPlan
from src.agent.time_window_gate import apply_learned_min, bump_min_window_days
from src.common.config import env, env_bool
from src.common.embedder import Embedder
from src.search.hybrid_search import run as hybrid_run
from src.search.rerank import rerank as rerank_apply
from src.llm.prompting import build_cited_context_with_map, system_prompt, user_prompt
from src.security.guardrails import postprocess_answer, enforce_citations
from src.agent.prompts import (
    answer_refine_system_prompt,
    answer_refine_user_prompt,
    query_improve_system_prompt,
    query_improve_user_prompt,
)
from src.llm.gateway import gateway
from src.agent.answer_quality import evidence_stats, needs_retry
from src.agent.citation_enforcer import enforce_claim_citations, claim_citation_stats
from src.search.code_extract import extract_codes
from src.common.redis_cache import cache
from src.common.metrics import ANSWER_RETRY_CALLS
from src.common.project_scope import scope_key, primary_project_id
from src.common.term_catalog import detect_hints, hints_to_acl_terms


try:
    # Optional orchestration
    from langgraph.graph import StateGraph, END  # type: ignore

    _HAS_LANGGRAPH = True
except Exception:
    StateGraph = None  # type: ignore
    END = None  # type: ignore
    _HAS_LANGGRAPH = False


def _need_refine(answer: str, *, min_len: int = 240) -> bool:
    if not env_bool("ANSWER_REFINE_ENABLED", "false"):
        return False
    a = (answer or "").strip()
    if len(a) < int(os.getenv("ANSWER_REFINE_MIN_LEN", str(min_len))):
        return True
    # If citations are too sparse, refinement can help.
    cites = [t for t in a.split() if t.startswith("[C") and t.endswith("]")]
    if len(set(cites)) < int(os.getenv("ANSWER_REFINE_MIN_CITES", "2")):
        return True
    return False


def node_plan(state: Dict[str, Any]) -> Dict[str, Any]:
    pids = state.get("project_ids")
    if not pids and state.get("project_id"):
        pids = [str(state.get("project_id"))]
    project_scope = scope_key(pids)
    state["project_scope"] = project_scope

    plan, dbg = plan_query(
        state.get("query") or "",
        tenant_id=str(state.get("tenant_id") or ""),
        project_scope=str(project_scope),
        mode=os.getenv("PLANNER_MODE", "auto"),
    )
    state["plan"] = plan
    state["plan_debug"] = dbg
    return state


def node_retrieve(state: Dict[str, Any]) -> Dict[str, Any]:
    plan: QueryPlan = state["plan"]
    tenant_id = state["tenant_id"]
    project_id = state.get("project_id")
    project_ids = state.get("project_ids")
    if not project_ids and project_id:
        project_ids = [str(project_id)]
    include_unassigned = bool(state.get("include_unassigned") or False)
    user_id = state.get("user_id")
    acl_terms = state["acl_terms"]
    sec_levels = state["sec_levels"]
    acl_bypass = bool(state.get("acl_bypass") or False)
    topk = int(state.get("topk") or 10)

    emb = Embedder()

    # Determine weights from plan; keep bounded.
    es_w = float(plan.route.es_weight or 1.0)
    vec_w = float(plan.route.vec_weight or 1.0)
    es_w = max(0.1, min(3.0, es_w))
    vec_w = max(0.1, min(3.0, vec_w))

    # Allow endpoint-level overrides
    is_chat = (state.get("agent_mode") == "chat") or ("max_context_items" in state)
    rr_override = state.get("rerank")

    if rr_override is not None:
        rr_override_s = str(rr_override).strip().lower()
        if rr_override_s in ("off", "disable", "disabled", "false"):
            rerank_enabled = False
            rerank_mode = None
        elif rr_override_s in ("heuristic", "llm"):
            rerank_enabled = True
            rerank_mode = rr_override_s
        else:
            rerank_enabled = True
            rerank_mode = str(plan.route.rerank_mode or "heuristic").strip().lower()
    else:
        if is_chat:
            rerank_enabled = True
            rerank_mode = str(os.getenv("CHAT_RERANK_MODE", "llm")).strip().lower()
        else:
            rerank_enabled = env_bool("RERANK_ENABLED", "false")
            rerank_mode = str(os.getenv("RERANK_MODE", str(plan.route.rerank_mode or "heuristic"))).strip().lower() if rerank_enabled else None

    rerank_force_llm = bool(state.get("rerank_force_llm") or False)

    # Graph routing
    graph_enabled = state.get("graph")
    if graph_enabled is None:
        graph_enabled = bool(plan.route.use_graph)
    graph_mode = state.get("graph_mode") or plan.route.graph_mode

    # Lexical vs semantic queries
    lex_q = plan.lexical_query.strip() or plan.rewritten_question.strip() or (state.get("query") or "")
    sem_q = plan.semantic_query.strip() or plan.rewritten_question.strip() or (state.get("query") or "")

    # ABAC context boosting terms (dept/site/trade) inferred from query.
    # These terms are used ONLY for ranking boosts (not as permission filters).
    term_hints = {}
    try:
        term_hints = (plan.debug or {}).get("term_hints") or {}
    except Exception:
        term_hints = {}
    if not term_hints:
        term_hints = detect_hints(state.get("query") or "")
    acl_boost_terms = hints_to_acl_terms(term_hints)

    # Allow LLM to explicitly emit ACL-like terms in expansions; treat them as boosts
    # and avoid polluting the lexical query.
    dept_p = (os.getenv("ACL_DEPT_PREFIX") or "dept:").strip() or "dept:"
    site_p = (os.getenv("ACL_SITE_PREFIX") or "site:").strip() or "site:"
    trade_p = (os.getenv("ACL_TRADE_PREFIX") or "trade:").strip() or "trade:"
    acl_like_prefixes = (dept_p, site_p, trade_p)
    # Ensure expansions influence lexical query even if LLM forgot to include them.
    if plan.expansions:
        lex_low = lex_q.lower()
        for t in (plan.expansions or [])[:8]:
            tt = str(t or "").strip()
            if not tt:
                continue
            if any(tt.startswith(p) for p in acl_like_prefixes if p):
                # treat as ABAC boost term
                acl_boost_terms.append(tt)
                continue
            if tt.lower() in lex_low:
                continue
            lex_q = (lex_q + " " + tt).strip()
            lex_low = lex_q.lower()

    # De-dup and cap boost terms
    seen_bt = set()
    bt: list[str] = []
    for x in acl_boost_terms:
        x2 = str(x or "").strip()
        if not x2:
            continue
        if x2 in seen_bt:
            continue
        seen_bt.add(x2)
        bt.append(x2)
    acl_boost_terms = bt[: int(os.getenv("ABAC_ACL_BOOST_TERMS_MAX", "12"))]
    state["acl_boost_terms"] = acl_boost_terms

    # Optional: apply time window filtering suggested by planner (days)
    time_window_days = plan.time_window_days
    tw_dbg = {}
    if env_bool("TIME_WINDOW_FILTER_ENABLED", "true") and time_window_days:
        time_window_days, tw_dbg = apply_learned_min(time_window_days, str(tenant_id), str(state.get("project_scope") or ""))
    state["time_window_debug"] = tw_dbg


    # Multi-query retrieval (chat): improved recall for broad/complex questions.
    # Guardrails:
    # - OFF by default
    # - In auto mode, only triggers when initial retrieval looks weak
    mq_mode = (os.getenv("MULTI_QUERY_MODE", "off") or "off").strip().lower()
    # Backward compatibility
    if env_bool("MULTI_QUERY_ENABLED", "false"):
        mq_mode = "always"
    has_mq = bool(is_chat) and bool(plan.search_queries)
    do_multi_always = has_mq and mq_mode in ("always", "true", "on")
    do_multi_auto = has_mq and mq_mode == "auto"

    def _retrieval_weak(res_obj: dict) -> bool:
        try:
            page = res_obj.get("page") or {}
            total = int((page.get("total_candidates") or 0))
        except Exception:
            total = 0
        # If we don't have enough candidates, multi-query helps.
        if total < max(18, topk * 3):
            return True
        # For synthesis intents, require at least 2 docs represented.
        intent_u = str(plan.intent or "").upper()
        if intent_u in ("EXPLAIN_SUMMARY", "RELATION_IMPACT"):
            docs = set()
            for it in (res_obj.get("results") or []):
                if it.get("type") == "chunk" and it.get("doc_id"):
                    docs.add(str(it.get("doc_id")))
            if len(docs) < 2:
                return True
        return False

    if not do_multi_always:
        # First-pass single query
        res0 = hybrid_run(
            lex_q,
            emb,
            tenant_id,
            project_id,
            acl_terms,
            sec_levels,
            topk=topk,
            es_w=es_w,
            vec_w=vec_w,
            include_approved_links=True,
            project_ids=project_ids,
            include_unassigned=include_unassigned,
            user_id=user_id,
            offset=int(state.get("offset") or 0),
            max_chunks_per_doc=int(state.get("max_chunks_per_doc") or 3),
            highlight=bool(state.get("highlight") or False),
            debug=bool(state.get("debug") or False),
            rerank_enabled=rerank_enabled,
            rerank_mode=rerank_mode,
            rerank_force_llm=rerank_force_llm,
            intent=plan.intent,
            graph_enabled=bool(graph_enabled) if graph_enabled is not None else None,
            graph_mode=str(graph_mode or "auto"),
            time_window_days=time_window_days,
            # new parameters (in our patched hybrid_search)
            semantic_query=sem_q,
            rerank_query=(plan.rewritten_question or state.get("query") or ""),
            preferred_doc_types=(plan.preferred_doc_types or []),
            preferred_taxonomies=(plan.preferred_taxonomies or []),
            acl_boost_terms=acl_boost_terms,
            acl_bypass=acl_bypass,
        )
        # Time-window auto-fix: planner may over-filter recency and kill recall.
        if env_bool("TIME_WINDOW_AUTOFIX_ENABLED", "true") and time_window_days:
            try:
                plan_days_i = int(time_window_days)
            except Exception:
                plan_days_i = 0
            max_plan = int(os.getenv("TIME_WINDOW_AUTOFIX_MAX_PLAN_DAYS", "90"))
            if plan_days_i > 0 and plan_days_i <= max_plan and _retrieval_weak(res0):
                widen_factor = float(os.getenv("TIME_WINDOW_AUTOFIX_FACTOR", "6"))
                fallback_days = int(os.getenv("TIME_WINDOW_AUTOFIX_FALLBACK_DAYS", "3650"))
                widened = int(min(max(plan_days_i * widen_factor, plan_days_i + 1), fallback_days))
                # Re-run once with widened window
                res_tw = hybrid_run(
                    lex_q,
                    emb,
                    tenant_id,
                    project_id,
                    acl_terms,
                    sec_levels,
                    topk=topk,
                    es_w=es_w,
                    vec_w=vec_w,
                    include_approved_links=True,
                    project_ids=project_ids,
                    include_unassigned=include_unassigned,
                    user_id=user_id,
                    offset=int(state.get("offset") or 0),
                    max_chunks_per_doc=int(state.get("max_chunks_per_doc") or 3),
                    highlight=bool(state.get("highlight") or False),
                    debug=bool(state.get("debug") or False),
                    rerank_enabled=rerank_enabled,
                    rerank_mode=rerank_mode,
                    rerank_force_llm=rerank_force_llm,
                    intent=plan.intent,
                    graph_enabled=bool(graph_enabled) if graph_enabled is not None else None,
                    graph_mode=str(graph_mode or "auto"),
                    time_window_days=widened,
                    semantic_query=sem_q,
                    rerank_query=(plan.rewritten_question or state.get("query") or ""),
                    preferred_doc_types=(plan.preferred_doc_types or []),
                    preferred_taxonomies=(plan.preferred_taxonomies or []),
                    acl_boost_terms=acl_boost_terms,
                    acl_bypass=acl_bypass,
                )
                # Accept if it improves candidate pool
                def _tc(r):
                    try:
                        return int(((r or {}).get("page") or {}).get("total_candidates") or 0)
                    except Exception:
                        return 0
                if _tc(res_tw) > _tc(res0):
                    state["time_window_debug"] = {**(tw_dbg or {}), "autofix": {"from": plan_days_i, "to": widened, "accepted": True}}
                    # Learn: next time, don't go below widened for this project.
                    bump_min_window_days(str(tenant_id), str(state.get("project_scope") or ""), widened)
                    time_window_days = widened
                    res0 = res_tw

        # Auto multi-query: only if retrieval looks weak.
        if do_multi_auto and _retrieval_weak(res0):
            state["debug_multi_triggered"] = True
            do_multi_always = True
        else:
            res = res0

    if do_multi_always:
        # De-dup queries; keep small
        seen = set()
        qs = []
        for x in [lex_q] + (plan.search_queries or []):
            x2 = (x or "").strip()
            if not x2:
                continue
            k = x2.lower()
            if k in seen:
                continue
            seen.add(k)
            qs.append(x2)

        max_q = int(os.getenv("MULTI_QUERY_MAX", "2"))
        qs = qs[: max(1, max_q)]

        merged_docs: Dict[str, dict] = {}
        merged_chunks: Dict[str, dict] = {}
        graph_ctx = None
        page = None
        debug_payloads = []

        # If we already ran the first query (auto mode), reuse it to avoid extra load.
        res_first = locals().get("res0") if "res0" in locals() else None

        for i, q_i in enumerate(qs):
            if i == 0 and isinstance(res_first, dict):
                res_i = res_first
            else:
                # Only first query uses graph to avoid overloading Neo4j.
                g_enabled_i = bool(graph_enabled) if i == 0 else False
                g_mode_i = str(graph_mode or "auto") if i == 0 else "off"

                res_i = hybrid_run(
                    q_i,
                    emb,
                    tenant_id,
                    project_id,
                    acl_terms,
                    sec_levels,
                    topk=max(40, topk),
                    es_w=es_w,
                    vec_w=vec_w,
                    include_approved_links=True,
                    project_ids=project_ids,
                    include_unassigned=include_unassigned,
                    user_id=user_id,
                    offset=0,
                    max_chunks_per_doc=int(state.get("max_chunks_per_doc") or 3),
                    highlight=False,
                    debug=bool(state.get("debug") or False),
                    rerank_enabled=False,  # rerank once after merge
                    rerank_mode=None,
                    rerank_force_llm=False,
                    intent=plan.intent,
                    graph_enabled=g_enabled_i,
                    graph_mode=g_mode_i,
                    time_window_days=time_window_days,
                    semantic_query=sem_q,
                    rerank_query=(plan.rewritten_question or state.get("query") or ""),
                    preferred_doc_types=(plan.preferred_doc_types or []),
                    preferred_taxonomies=(plan.preferred_taxonomies or []),
                    acl_boost_terms=acl_boost_terms,
                    acl_bypass=acl_bypass,
                )

            if i == 0:
                graph_ctx = res_i.get("graph")
                page = res_i.get("page")
            if state.get("debug"):
                debug_payloads.append({"q": q_i, "debug": res_i.get("debug")})

            for it in res_i.get("results") or []:
                if it.get("type") == "doc":
                    did = str(it.get("doc_id") or "")
                    if did and did not in merged_docs:
                        merged_docs[did] = it
                elif it.get("type") == "chunk":
                    cid = str(it.get("chunk_id") or "")
                    if not cid:
                        continue
                    prev = merged_chunks.get(cid)
                    if prev is None:
                        merged_chunks[cid] = it
                    else:
                        # keep the best fused score among queries
                        try:
                            if float(it.get("fused_score") or 0.0) > float(prev.get("fused_score") or 0.0):
                                merged_chunks[cid] = it
                        except Exception:
                            pass

        docs = list(merged_docs.values())[:2]
        chunks = sorted(merged_chunks.values(), key=lambda x: float(x.get("fused_score") or 0.0), reverse=True)
        merged_results = docs + chunks

        rr_q = (plan.rewritten_question or state.get("query") or "").strip()
        rr = rerank_apply(rr_q, merged_results, enabled=rerank_enabled, mode=rerank_mode, force_llm=rerank_force_llm)

        res = {
            "rerank_mode": rr.get("mode"),
            "results": rr.get("results"),
            "page": page,
            "graph": graph_ctx,
        }
        if state.get("debug"):
            res["debug"] = {"multi": True, "queries": qs, "per_query": debug_payloads}

    state["search"] = res
    state["lexical_query"] = lex_q
    state["semantic_query"] = sem_q
    return state


def node_answer(state: Dict[str, Any]) -> Dict[str, Any]:
    plan: QueryPlan = state["plan"]
    query = state.get("query") or ""
    want_followups = bool(state.get("followups") or False)

    results = (state.get("search") or {}).get("results") or []
    graph = (state.get("search") or {}).get("graph")
    max_ctx = int(state.get("max_context_items") or 8)

    ctx, cmap = build_cited_context_with_map(results, max_ctx, graph=graph, intent=plan.intent, query=query)

    policy_note = ""
    max_tokens = int(env("CHAT_MAX_TOKENS", "750"))
    temperature = float(env("CHAT_TEMPERATURE", "0.15"))

    msg = [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": user_prompt(query, ctx, policy_note, want_followups=want_followups, intent=plan.intent)},
    ]

    resp = gateway.chat_text(msg, max_tokens=max_tokens, temperature=temperature)
    ans = resp.text
    ans = postprocess_answer(ans)
    ans = enforce_citations(ans)

    state["context"] = ctx
    state["citation_map"] = cmap
    state["answer_draft"] = ans

    # Evidence stats (for debugging/quality decisions)
    stats = evidence_stats(ans, cmap)
    state["answer_evidence"] = stats

    # Optional: one retry with LLM query improvement if evidence is weak
    if env_bool("ANSWER_RETRY_ENABLED", "false") and gateway.enabled:
        retried = int(state.get("retry_count") or 0)
        if retried < int(os.getenv("ANSWER_RETRY_MAX", "1")):
            do_retry, reason = needs_retry(stats, intent=plan.intent)
            if do_retry:
                # Cache query-improve result to reduce repeated cost.
                cache_key = {
                    "q": query,
                    "intent": plan.intent,
                    "lex": state.get("lexical_query") or plan.lexical_query,
                    "v": 1,
                    "tenant_id": str(state.get("tenant_id") or ""),
                    "project_scope": str(state.get("project_scope") or ""),
                }
                improved = cache.get("query_improve", cache_key)
                if not isinstance(improved, dict):
                    graph_ctx = (state.get("search") or {}).get("graph") or {}
                    gctx = (graph_ctx.get("context") if isinstance(graph_ctx, dict) else None) or {}
                    graph_terms = []
                    try:
                        graph_terms = [str(e.get("key")) for e in (gctx.get("top_entities") or []) if isinstance(e, dict) and e.get("key")]
                    except Exception:
                        graph_terms = []

                    codes = list(dict.fromkeys([*(extract_codes(query) or []), *(extract_codes(ctx) or [])]))[:10]
                    msg2 = [
                        {"role": "system", "content": query_improve_system_prompt()},
                        {
                            "role": "user",
                            "content": query_improve_user_prompt(
                                user_query=query,
                                intent=plan.intent,
                                current_lexical_query=str(state.get("lexical_query") or plan.lexical_query),
                                current_semantic_query=str(state.get("semantic_query") or plan.semantic_query),
                                current_expansions=plan.expansions or [],
                                extracted_codes=codes,
                                graph_terms=graph_terms,
                            ),
                        },
                    ]
                    try:
                        improved = gateway.chat_json(
                            msg2,
                            max_tokens=int(os.getenv("QUERY_IMPROVE_MAX_TOKENS", "260")),
                            temperature=0.0,
                            timeout=int(os.getenv("QUERY_IMPROVE_TIMEOUT_SEC", "15")),
                        )
                    except Exception:
                        improved = {}
                    cache.set(
                        "query_improve",
                        cache_key,
                        improved,
                        ttl=int(os.getenv("CACHE_TTL_QUERY_IMPROVE", "300")),
                    )

                # Apply improved queries if present
                new_lex = str((improved or {}).get("lexical_query") or "").strip()
                new_sem = str((improved or {}).get("semantic_query") or "").strip()
                extra_terms = [str(x).strip() for x in ((improved or {}).get("expansions") or []) if str(x).strip()]
                search_queries = [str(x).strip() for x in ((improved or {}).get("search_queries") or []) if str(x).strip()]
                if extra_terms:
                    # Ensure extra terms influence lexical query
                    base = new_lex or str(state.get("lexical_query") or plan.lexical_query or query)
                    for t in extra_terms[:8]:
                        if t.lower() not in base.lower():
                            base = (base + " " + t).strip()
                    new_lex = base

                if new_lex:
                    try:
                        # Re-run retrieval once (bounded) and re-answer.
                        emb = Embedder()
                        tenant_id = state.get("tenant_id")
                        project_id = state.get("project_id")
                        project_ids = state.get("project_ids")
                        include_unassigned = bool(state.get("include_unassigned") or False)
                        user_id = state.get("user_id")
                        acl_terms = state.get("acl_terms")
                        sec_levels = state.get("sec_levels")
                        topk2 = max(int(state.get("topk") or 10), int(os.getenv("ANSWER_RETRY_TOPK", "14")))
                        res2 = hybrid_run(
                            new_lex,
                            emb,
                            tenant_id,
                            project_id,
                            acl_terms,
                            sec_levels,
                            topk=topk2,
                            es_w=1.0,
                            vec_w=1.0,
                            include_approved_links=True,
                            project_ids=project_ids,
                            include_unassigned=include_unassigned,
                            user_id=user_id,
                            offset=0,
                            max_chunks_per_doc=int(state.get("max_chunks_per_doc") or 3),
                            highlight=False,
                            debug=bool(state.get("debug") or False),
                            rerank_enabled=True,
                            rerank_mode=str(os.getenv("CHAT_RERANK_MODE", "llm")),
                            rerank_force_llm=True,
                            intent=plan.intent,
                            graph_enabled=bool(state.get("graph")) if state.get("graph") is not None else True,
                            graph_mode=str(state.get("graph_mode") or os.getenv("CHAT_GRAPH_MODE", "always")),
                            time_window_days=plan.time_window_days,
                            semantic_query=(new_sem or state.get("semantic_query") or plan.semantic_query or query),
                            rerank_query=(plan.rewritten_question or query),
                            preferred_doc_types=(plan.preferred_doc_types or []),
                            preferred_taxonomies=(plan.preferred_taxonomies or []),
                            acl_bypass=bool(state.get("acl_bypass") or False),
                        )
                        results2 = (res2.get("results") or [])
                        graph2 = res2.get("graph")
                        ctx2, cmap2 = build_cited_context_with_map(results2, max_ctx, graph=graph2, intent=plan.intent, query=query)
                        msg3 = [
                            {"role": "system", "content": system_prompt()},
                            {"role": "user", "content": user_prompt(query, ctx2, policy_note, want_followups=want_followups, intent=plan.intent)},
                        ]
                        resp2 = gateway.chat_text(msg3, max_tokens=max_tokens, temperature=temperature)
                        ans2 = enforce_citations(postprocess_answer(resp2.text))

                        # Accept retry if evidence improves.
                        stats2 = evidence_stats(ans2, cmap2)
                        accept = stats2.get("unique_citations", 0) >= stats.get("unique_citations", 0)
                        if accept:
                            state["search"] = res2
                            state["lexical_query"] = new_lex
                            state["semantic_query"] = (new_sem or state.get("semantic_query") or plan.semantic_query or query)
                            state["context"] = ctx2
                            state["citation_map"] = cmap2
                            state["answer_draft"] = ans2
                            state["answer_evidence"] = stats2
                            state["retry_count"] = retried + 1
                            state["answer_retry"] = {"used": True, "reason": reason, "improved": improved}
                            ANSWER_RETRY_CALLS.labels(outcome="accepted").inc()
                        else:
                            state["answer_retry"] = {"used": True, "reason": reason, "improved": improved, "accepted": False}
                            ANSWER_RETRY_CALLS.labels(outcome="rejected").inc()
                    except Exception:
                        state["answer_retry"] = {"used": True, "reason": reason, "error": "retry_failed"}
                        ANSWER_RETRY_CALLS.labels(outcome="error").inc()

    return state


def node_refine(state: Dict[str, Any]) -> Dict[str, Any]:
    query = state.get("query") or ""
    ctx = state.get("context") or ""
    draft = state.get("answer_draft") or ""

    plan: QueryPlan | None = state.get("plan")

    ans = draft
    refined_used = False

    if _need_refine(draft):
        msg = [
            {"role": "system", "content": answer_refine_system_prompt()},
            {"role": "user", "content": answer_refine_user_prompt(query, draft, ctx)},
        ]
        resp = gateway.chat_text(
            msg,
            max_tokens=int(os.getenv("ANSWER_REFINE_MAX_TOKENS", "420")),
            temperature=float(os.getenv("ANSWER_REFINE_TEMPERATURE", "0.0")),
        )
        ans = resp.text
        ans = postprocess_answer(ans)
        ans = enforce_citations(ans)
        refined_used = True

    # Claim-level citation enforcement (1-pass, only if needed)
    try:
        cc_stats = claim_citation_stats(ans)
        state["claim_citation_stats"] = cc_stats
        if gateway.enabled:
            fixed, info = enforce_claim_citations(
                question=query,
                answer=ans,
                context=ctx,
                intent=(getattr(plan, "intent", None) if plan else None),
                max_tokens=int(os.getenv("CLAIM_CITATION_ENFORCE_MAX_TOKENS", "650")),
                temperature=float(os.getenv("CLAIM_CITATION_ENFORCE_TEMPERATURE", "0.0")),
            )
            ans = postprocess_answer(fixed)
            ans = enforce_citations(ans)
            state["claim_citation_enforce"] = info
    except Exception as e:
        state["claim_citation_error"] = str(e)[:160]

    state["answer"] = ans
    state["answer_refined"] = refined_used
    return state


def _build_langgraph(mode: str = "chat"):
    if not _HAS_LANGGRAPH:
        return None
    g = StateGraph(dict)
    g.add_node("plan", node_plan)
    g.add_node("retrieve", node_retrieve)
    if mode == "chat":
        g.add_node("answer", node_answer)
        g.add_node("refine", node_refine)
        g.set_entry_point("plan")
        g.add_edge("plan", "retrieve")
        g.add_edge("retrieve", "answer")
        g.add_edge("answer", "refine")
        g.add_edge("refine", END)
    else:
        g.set_entry_point("plan")
        g.add_edge("plan", "retrieve")
        g.add_edge("retrieve", END)
    return g.compile()


_CHAT_GRAPH = None
_SEARCH_GRAPH = None


def run_pipeline(state: Dict[str, Any], *, mode: str = "chat") -> Dict[str, Any]:
    """Run the QA/search pipeline.

    If LangGraph is available and enabled, use it; otherwise run sequentially.
    """
    use_lg = env_bool("AGENT_USE_LANGGRAPH", "true") and _HAS_LANGGRAPH
    if use_lg:
        global _CHAT_GRAPH, _SEARCH_GRAPH
        if mode == "chat":
            if _CHAT_GRAPH is None:
                _CHAT_GRAPH = _build_langgraph("chat")
            return _CHAT_GRAPH.invoke(state)
        else:
            if _SEARCH_GRAPH is None:
                _SEARCH_GRAPH = _build_langgraph("search")
            return _SEARCH_GRAPH.invoke(state)

    # Fallback: sequential
    state = node_plan(state)
    state = node_retrieve(state)
    if mode == "chat":
        state = node_answer(state)
        state = node_refine(state)
    return state