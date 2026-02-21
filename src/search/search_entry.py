from src.search.query_expansion import expand_query
from src.search.intent_router import detect
from src.search.hybrid_search import run as hybrid_run
from src.common.embedder import Embedder


def _rerank_overrides(rerank: str | None):
    if not rerank:
        return None, None
    r = (rerank or "").strip().lower()
    if r in ["off", "disable", "disabled", "false"]:
        return False, None
    if r in ["heuristic", "llm"]:
        return True, r
    # unknown => ignore
    return None, None


def search(
    query,
    tenant_id,
    project_id,
    acl_terms,
    sec_levels,
    topk=10,
    include_approved_links=True,
    page: int = 0,
    page_size: int | None = None,
    max_chunks_per_doc: int = 3,
    highlight: bool = False,
    debug: bool = False,
    rerank: str | None = None,
    rerank_force_llm: bool = False,
    # Knowledge Graph augmentation (Neo4j) – optional
    graph: bool | None = None,
    graph_mode: str | None = None,
    # Multi-project / unscoped support
    project_ids: list[str] | None = None,
    include_unassigned: bool = False,
    user_id: str | None = None,
    acl_bypass: bool = False,
):
    intent = detect(query)
    effective_query, added_terms = expand_query(query, intent=intent)
    page = int(page or 0)
    page_size = int(page_size or topk)
    offset = page * page_size
    topk_effective = page_size
    emb = Embedder()

    rr_enabled, rr_mode = _rerank_overrides(rerank)

    if intent == "CODE_LOOKUP":
        res = hybrid_run(
            effective_query,
            emb,
            tenant_id,
            project_id,
            acl_terms,
            sec_levels,
            topk=topk_effective,
            es_w=1.6,
            vec_w=0.8,
            include_approved_links=include_approved_links,
            project_ids=project_ids,
            include_unassigned=include_unassigned,
            user_id=user_id,
            offset=offset,
            max_chunks_per_doc=max_chunks_per_doc,
            highlight=highlight,
            debug=debug,
            rerank_enabled=rr_enabled,
            rerank_mode=rr_mode,
            rerank_force_llm=rerank_force_llm,
            intent=intent,
            graph_enabled=graph,
            graph_mode=graph_mode,
            acl_bypass=bool(acl_bypass),
        )
    else:
        res = hybrid_run(
            effective_query,
            emb,
            tenant_id,
            project_id,
            acl_terms,
            sec_levels,
            topk=topk_effective,
            es_w=1.0,
            vec_w=1.2 if intent == "EXPLAIN_SUMMARY" else 1.0,
            include_approved_links=include_approved_links,
            project_ids=project_ids,
            include_unassigned=include_unassigned,
            user_id=user_id,
            offset=offset,
            max_chunks_per_doc=max_chunks_per_doc,
            highlight=highlight,
            debug=debug,
            rerank_enabled=rr_enabled,
            rerank_mode=rr_mode,
            rerank_force_llm=rerank_force_llm,
            intent=intent,
            graph_enabled=graph,
            graph_mode=graph_mode,
            acl_bypass=bool(acl_bypass),
        )

    return {
        "intent": intent,
        "query_effective": effective_query,
        "query_added_terms": added_terms,
        "rerank_mode": res.get("rerank_mode", "disabled"),
        "graph": res.get("graph"),
        "page": res.get("page"),
        "debug": res.get("debug"),
        "results": res.get("results", []),
    }
