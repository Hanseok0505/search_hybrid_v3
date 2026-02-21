from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from src.agent.pipeline import run_pipeline
from src.ops.query_logger import query_logger
from src.agent.schemas import QueryPlan


def run_search_agent(
    query: str,
    *,
    tenant_id: str,
    project_id: str | None,
    project_ids: Optional[List[str]] = None,
    include_unassigned: bool = False,
    acl_terms: List[str],
    sec_levels: List[str],
    user_id: Optional[str] = None,
    topk: int = 10,
    page: int = 0,
    page_size: Optional[int] = None,
    max_chunks_per_doc: int = 3,
    highlight: bool = False,
    debug: bool = False,
    rerank: Optional[str] = None,
    graph: Optional[bool] = None,
    graph_mode: Optional[str] = None,
    acl_bypass: bool = False,
) -> Dict[str, Any]:
    t0 = time.time()

    page = int(page or 0)
    page_size = int(page_size or topk)
    offset = page * page_size

    state = {
        "agent_mode": "search",
        "query": query,
        "tenant_id": tenant_id,
        "project_id": project_id,
        "project_ids": project_ids,
        "include_unassigned": include_unassigned,
        "user_id": user_id,
        "acl_terms": acl_terms,
        "acl_bypass": bool(acl_bypass),
        "sec_levels": sec_levels,
        "topk": page_size,
        "offset": offset,
        "max_chunks_per_doc": max_chunks_per_doc,
        "highlight": highlight,
        "debug": debug,
        "rerank": rerank,
        "graph": graph,
        "graph_mode": graph_mode,
    }

    out = run_pipeline(state, mode="search")
    plan: QueryPlan = out.get("plan")

    search = out.get("search") or {}
    resp = {
        "intent": getattr(plan, "intent", None) if plan else None,
        "query_effective": out.get("lexical_query"),
        "query_added_terms": (plan.expansions if plan else []),
        "rerank_mode": search.get("rerank_mode", "disabled"),
        "graph": search.get("graph"),
        "page": {"page": page, "page_size": page_size, **(search.get("page") or {})},
        "results": search.get("results", []),
        "latency_ms": int((time.time() - t0) * 1000),
    }
    if debug:
        resp["debug"] = {
            "planner": out.get("plan_debug"),
            "semantic_query": out.get("semantic_query"),
            "plan_notes": getattr(plan, "notes", None) if plan else None,
            "plan": plan.model_dump() if plan else None,
            "search_debug": search.get("debug"),
            "time_window_debug": out.get("time_window_debug"),
        }
    return resp


def run_chat_agent(
    query: str,
    *,
    tenant_id: str,
    project_id: str | None,
    project_ids: Optional[List[str]] = None,
    include_unassigned: bool = False,
    acl_terms: List[str],
    sec_levels: List[str],
    user_id: Optional[str] = None,
    topk: int = 10,
    max_context_items: int = 8,
    rerank: Optional[str] = None,
    rerank_force_llm: bool = True,
    graph: Optional[bool] = True,
    graph_mode: Optional[str] = None,
    followups: bool = True,
    acl_bypass: bool = False,
) -> Dict[str, Any]:
    t0 = time.time()

    state = {
        "agent_mode": "chat",
        "query": query,
        "tenant_id": tenant_id,
        "project_id": project_id,
        "project_ids": project_ids,
        "include_unassigned": include_unassigned,
        "user_id": user_id,
        "acl_terms": acl_terms,
        "acl_bypass": bool(acl_bypass),
        "sec_levels": sec_levels,
        "topk": topk,
        "max_context_items": max_context_items,
        "rerank": rerank,
        "rerank_force_llm": rerank_force_llm,
        "graph": graph,
        "graph_mode": graph_mode,
        "followups": followups,
    }

    out = run_pipeline(state, mode="chat")
    plan: QueryPlan = out.get("plan")
    search = out.get("search") or {}

    # Operational query log (sampled)
    try:
        query_logger.log(
            event="chat",
            query=query,
            tenant_id=str(tenant_id),
            project_id=str(project_id or ""),
            user_id=(user_id or None),
            meta={
                "intent": getattr(plan, "intent", None) if plan else None,
                "doc_types": getattr(plan, "preferred_doc_types", None) if plan else None,
                "time_window": getattr(plan, "time_window_days", None) if plan else None,
                "project_ids": project_ids or None,
            },
        )
    except Exception:
        pass

    ans = out.get("answer") or out.get("answer_draft") or ""
    citation_map = out.get("citation_map") or []

    # Evidence coverage metrics (cheap)
    evidence_raw = out.get("answer_evidence") or {}
    # Backward-compatible view
    evidence = dict(evidence_raw) if isinstance(evidence_raw, dict) else {}
    if evidence:
        evidence.setdefault("context_items", evidence.get("total_blocks"))
        evidence.setdefault("citations_used", evidence.get("unique_citations"))
        evidence.setdefault("unique_docs_in_context", evidence.get("unique_docs_in_context"))
        evidence.setdefault("unique_docs_cited", evidence.get("unique_docs_cited"))
    used = evidence.get("used_citations") or []

    resp = {
        "intent": getattr(plan, "intent", None) if plan else None,
        "query_effective": out.get("lexical_query"),
        "query_added_terms": (plan.expansions if plan else []),
        "rerank_mode": search.get("rerank_mode", "disabled"),
        "graph": search.get("graph"),
        "evidence": evidence,
        "answer_retry": out.get("answer_retry"),
        "answer": ans,
        "citations_used": used,
        "citation_map": citation_map,
        "results": search.get("results", []),
        "latency_ms": int((time.time() - t0) * 1000),
    }
    return resp