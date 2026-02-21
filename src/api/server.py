from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Optional, List
import os
import time

# UI: 프로젝트 루트의 ui/ 폴더를 /ui 에 마운트 (cwd 무관)
_APP_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_UI_DIR = os.path.join(_APP_ROOT, "ui")

from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
from fastapi.responses import Response

from src.api.auth import decode_token, acl_terms_from_claims, tenant_project_from_claims, acl_bypass_from_claims
from src.api.ratelimit_cache import cache, enforce_rate_limit
from src.api.logging_mw import JsonLoggingMiddleware
from src.search.search_entry import search as unified_search
from src.agent.entry import run_search_agent, run_chat_agent
from src.llm.prompting import build_cited_context_with_map, system_prompt, user_prompt
from src.security.guardrails import precheck_query, postprocess_answer, enforce_citations
from src.security.access_control import allowed_sec_levels, normalize_requested_sec
from src.audit.audit_logger import build_base, emit
from src.api.events import UXEvent, append_event
from src.api.deps_metrics import update_deps_metrics
from src.api.healthz import check_es, check_milvus, check_neo4j
from src.api.admin_softlinks import router as softlink_admin_router
from src.api.softlinks_view import router as softlinks_view_router
from src.api.admin_docs import router as admin_docs_router
from src.api.admin_config import router as admin_config_router
from src.api.admin_acl import router as admin_acl_router
from src.common.config import env, env_bool
from src.common.project_scope import (
    normalize_project_ids,
    build_effective_project_filter,
    scope_key,
    primary_project_id,
)

REQ_COUNT = Counter("api_requests_total","Total API requests",["path","status"])
REQ_LAT = Histogram("api_request_latency_seconds","Request latency",["path"])
SEARCH_COUNT = Counter("search_requests_total","Total search requests",["intent"])

app = FastAPI(title="Construction Search API", version="1.2.0")
app.add_middleware(JsonLoggingMiddleware)
app.mount("/ui", StaticFiles(directory=_UI_DIR, html=True), name="ui")
app.include_router(softlink_admin_router)
app.include_router(softlinks_view_router)
app.include_router(admin_docs_router)
app.include_router(admin_config_router)
app.include_router(admin_acl_router)

class SearchRequest(BaseModel):
    query: str
    # project scoping
    # - project_id: legacy single-project input
    # - project_ids: optional multi-project scope
    project_id: Optional[str] = None
    project_ids: Optional[List[str]] = None
    sec_levels: List[str] = ["low","public","confidential-high"]
    topk: int = 10
    include_approved_links: bool = True
    page: int = 0
    page_size: Optional[int] = None
    max_chunks_per_doc: int = 3
    highlight: bool = False
    debug: bool = False
    # Knowledge Graph augmentation (Neo4j): None=auto, true/false to force
    graph: Optional[bool] = None
    graph_mode: Optional[str] = None
    # optional per-request override: disabled | heuristic | llm
    rerank: Optional[str] = None

class ChatRequest(BaseModel):
    query: str
    project_id: Optional[str] = None
    project_ids: Optional[List[str]] = None
    sec_levels: List[str] = ["low","public","confidential-high"]
    topk: int = 10
    max_context_items: int = 8
    # optional per-request override: disabled | heuristic | llm
    rerank: Optional[str] = None
    # when true, bypass LLM gating (useful for answer quality)
    rerank_force_llm: bool = True
    # Knowledge Graph augmentation (Neo4j)
    graph: Optional[bool] = True
    graph_mode: Optional[str] = None
    # add 3 follow-up question suggestions at the end
    followups: bool = True

@app.get("/healthz")
def healthz():
    return {"status":"ok"}

@app.get("/readyz")
def readyz():
    update_deps_metrics()
    ok = {"es":check_es(),"milvus":check_milvus(),"neo4j":check_neo4j()}
    return {"status":"ok" if all(ok.values()) else "degraded", "checks": ok}

@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

@app.post("/search")
def search(req: SearchRequest, request: Request, authorization: Optional[str]=Header(default=None)):
    t0=time.time(); path="/search"
    claims=decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)

    requested_projects = normalize_project_ids(req.project_id, req.project_ids)
    # Authorization: if explicit projects were requested, they must be allowed.
    if allowed_projects and requested_projects:
        for p in requested_projects:
            if p not in allowed_projects:
                raise HTTPException(403, "Project not allowed")

    proj_filter, include_unassigned, _explicit_scope = build_effective_project_filter(
        requested_projects,
        allowed_projects,
        include_unassigned_in_project_scope=env_bool("INCLUDE_UNASSIGNED_DOCS_IN_PROJECT_SCOPE", "false"),
        include_unassigned_in_tenant_scope=env_bool("INCLUDE_UNASSIGNED_DOCS_IN_TENANT_SCOPE", "true"),
    )
    project_primary = primary_project_id(proj_filter)

    acl_terms = acl_terms_from_claims(claims)
    acl_bypass = acl_bypass_from_claims(claims)
    allowed = allowed_sec_levels(claims)
    sec_levels = normalize_requested_sec(req.sec_levels, allowed)

    enforce_rate_limit(f"{tenant_id}:{claims.get('sub','anon') if claims else 'anon'}:{path}")

    ck={"q":req.query,"p":(proj_filter or []),"unassigned":include_unassigned,"acl":sorted(acl_terms),"acl_bypass":bool(acl_bypass),"sec":sec_levels,"topk":req.topk,"incl":req.include_approved_links,"page":req.page,"page_size":req.page_size,"max_chunks_per_doc":req.max_chunks_per_doc,"highlight":req.highlight,"rerank":req.rerank,"graph":req.graph,"graph_mode":req.graph_mode}
    cached=cache.get("search", ck)
    if cached:
        cached["latency_ms"]=int((time.time()-t0)*1000)
        return cached

    with REQ_LAT.labels(path).time():
        if env_bool("AGENT_ENABLED", "true"):
            out = run_search_agent(
                req.query,
                tenant_id=tenant_id,
                project_id=project_primary,
                project_ids=proj_filter,
                include_unassigned=include_unassigned,
                acl_terms=acl_terms,
                sec_levels=sec_levels,
                topk=req.topk,
                page=req.page,
                page_size=req.page_size,
                max_chunks_per_doc=req.max_chunks_per_doc,
                highlight=req.highlight,
                debug=req.debug,
                rerank=req.rerank,
                graph=req.graph,
                graph_mode=req.graph_mode,
                user_id=(claims.get("sub") if claims else None),
                acl_bypass=bool(acl_bypass),
            )
        else:
            out = unified_search(
                req.query,
                tenant_id,
                project_primary,
                acl_terms,
                sec_levels,
                req.topk,
                include_approved_links=req.include_approved_links,
                page=req.page,
                page_size=req.page_size,
                max_chunks_per_doc=req.max_chunks_per_doc,
                highlight=req.highlight,
                debug=req.debug,
                rerank=req.rerank,
                graph=req.graph,
                graph_mode=req.graph_mode,
                project_ids=proj_filter,
                include_unassigned=include_unassigned,
                user_id=(claims.get("sub") if claims else None),
                acl_bypass=bool(acl_bypass),
            )

    resp={"intent":out["intent"],"query_effective":out.get("query_effective"),"query_added_terms":out.get("query_added_terms"),"page":out.get("page"),"rerank_mode":out.get("rerank_mode","disabled"),
        "graph": out.get("graph"),"results":out["results"],"debug":(out.get("debug") if req.debug else None),"latency_ms":int((time.time()-t0)*1000)}
    cache.set("search", ck, resp)

    proj_label = scope_key(proj_filter)
    dept_key = env("ACL_CLAIM_DEPARTMENTS_KEY", "departments")
    departments = (claims.get(dept_key, []) if claims else []) or []
    base=build_base(tenant_id, proj_label, path, claims.get("sub") if claims else None,
                    claims.get("roles",[]) if claims else [], claims.get("groups",[]) if claims else [],
                    departments,
                    req.query, sec_levels, len(acl_terms), request.state.req_id, request.state.trace_id, ip=(request.client.host if request.client else None), user_agent=request.headers.get("user-agent"))
    emit({**base,"decision":"allowed","latency_ms":resp["latency_ms"],"returned_doc_ids":list({r.get("doc_id") for r in resp["results"] if r.get("doc_id")})[:10]})
    SEARCH_COUNT.labels(out["intent"]).inc()
    REQ_COUNT.labels(path,"200").inc()
    return resp

@app.post("/chat")
def chat(req: ChatRequest, request: Request, authorization: Optional[str]=Header(default=None)):
    t0=time.time(); path="/chat"
    claims=decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)

    requested_projects = normalize_project_ids(req.project_id, req.project_ids)
    if allowed_projects and requested_projects:
        for p in requested_projects:
            if p not in allowed_projects:
                raise HTTPException(403, "Project not allowed")

    proj_filter, include_unassigned, _explicit_scope = build_effective_project_filter(
        requested_projects,
        allowed_projects,
        include_unassigned_in_project_scope=env_bool("INCLUDE_UNASSIGNED_DOCS_IN_PROJECT_SCOPE", "false"),
        include_unassigned_in_tenant_scope=env_bool("INCLUDE_UNASSIGNED_DOCS_IN_TENANT_SCOPE", "true"),
    )
    project_primary = primary_project_id(proj_filter)

    acl_terms=acl_terms_from_claims(claims)
    acl_bypass = acl_bypass_from_claims(claims)
    allowed = allowed_sec_levels(claims)
    sec_levels = normalize_requested_sec(req.sec_levels, allowed)

    enforce_rate_limit(f"{tenant_id}:{claims.get('sub','anon') if claims else 'anon'}:{path}")

    d=precheck_query(req.query)
    if not d.allowed and d.hard_block:
        raise HTTPException(403, d.reason)

    # Chat-specific defaults (quality-first but controllable)
    effective_rerank = (req.rerank or env("CHAT_RERANK_MODE","llm")).strip().lower()
    want_followups = bool(req.followups) and env_bool("CHAT_FOLLOWUPS_ENABLED","true")

    ck={
        "q":req.query,
        "p":(proj_filter or []),
        "unassigned":include_unassigned,
        "acl":sorted(acl_terms),
        "acl_bypass":bool(acl_bypass),
        "sec":sec_levels,
        "topk":req.topk,
        "max_ctx":req.max_context_items,
        "rerank":effective_rerank,
        "force":bool(req.rerank_force_llm),
        "graph":bool(req.graph) if req.graph is not None else True,
        "graph_mode": (req.graph_mode or env("CHAT_GRAPH_MODE","always")).strip().lower(),
        "followups":want_followups
    }
    cached=cache.get("chat", ck)
    if cached:
        cached["latency_ms"]=int((time.time()-t0)*1000)
        return cached

    if env_bool("AGENT_ENABLED", "true"):
        resp = run_chat_agent(
            req.query,
            tenant_id=tenant_id,
            project_id=project_primary,
            project_ids=proj_filter,
            include_unassigned=include_unassigned,
            acl_terms=acl_terms,
            sec_levels=sec_levels,
            topk=req.topk,
            max_context_items=req.max_context_items,
            rerank=effective_rerank,
            rerank_force_llm=bool(req.rerank_force_llm),
            graph=bool(req.graph) if req.graph is not None else True,
            graph_mode=(req.graph_mode or env("CHAT_GRAPH_MODE","always")).strip().lower(),
            followups=want_followups,
            user_id=(claims.get("sub") if claims else None),
            acl_bypass=bool(acl_bypass),
        )
        # ensure latency_ms matches server timing
        resp["latency_ms"] = int((time.time() - t0) * 1000)
    else:
        out=unified_search(
            req.query,
            tenant_id,
            project_primary,
            acl_terms,
            sec_levels,
            req.topk,
            include_approved_links=True,
            rerank=effective_rerank,
            rerank_force_llm=bool(req.rerank_force_llm),
            graph=bool(req.graph) if req.graph is not None else True,
            graph_mode=(req.graph_mode or env("CHAT_GRAPH_MODE","always")).strip().lower(),
            project_ids=proj_filter,
            include_unassigned=include_unassigned,
            user_id=(claims.get("sub") if claims else None),
            acl_bypass=bool(acl_bypass),
        )

        ctx, citation_map = build_cited_context_with_map(out["results"], req.max_context_items, graph=out.get("graph"), intent=out.get("intent"))
        policy_note="\nPolicy: no raw text.\n" if "raw" in d.reason.lower() else ""
        max_tokens=int(env("CHAT_MAX_TOKENS","750"))
        temperature=float(env("CHAT_TEMPERATURE","0.15"))

        # legacy path (no agent)
        from src.llm.client import chat_completion, extract_text
        llm=chat_completion(
            [
                {"role":"system","content":system_prompt()},
                {"role":"user","content":user_prompt(req.query, ctx, policy_note, want_followups=want_followups, intent=out.get("intent"))}
            ],
            max_tokens=max_tokens,
            temperature=temperature
        )
        ans=extract_text(llm)
        ans=postprocess_answer(ans)
        ans=enforce_citations(ans)

        used=sorted({tok.strip("[]") for tok in ans.replace("\n"," ").split() if tok.startswith("[C") and tok.endswith("]")})
        # Evidence coverage metrics
        labels_in_ctx = [c.get("label") for c in (citation_map or []) if isinstance(c, dict) and c.get("label")]
        used_set = set(used)
        ctx_items = len(labels_in_ctx)
        used_cnt = len(used_set)
        coverage_ratio = round(used_cnt / max(1, ctx_items), 3)
        ctx_docs = {c.get("doc_id") for c in (citation_map or []) if isinstance(c, dict) and c.get("doc_id")}
        used_docs = {c.get("doc_id") for c in (citation_map or []) if isinstance(c, dict) and c.get("label") in used_set and c.get("doc_id")}
        doc_coverage_ratio = round(len(used_docs) / max(1, len(ctx_docs)), 3) if ctx_docs else 0.0
        evidence = {
            "context_items": ctx_items,
            "citations_used": used_cnt,
            "coverage_ratio": coverage_ratio,
            "unique_docs_in_context": len(ctx_docs),
            "unique_docs_cited": len(used_docs),
            "doc_coverage_ratio": doc_coverage_ratio,
        }

        resp={
            "intent":out["intent"],
            "query_effective":out.get("query_effective"),
            "query_added_terms":out.get("query_added_terms"),
            "rerank_mode":out.get("rerank_mode","disabled"),
            "graph": out.get("graph"),
            "evidence": evidence,
            "answer":ans,
            "citations_used":used,
            "citation_map":citation_map,
            "results":out["results"],
            "latency_ms":int((time.time()-t0)*1000)
        }

    # unify variable for audit logger
    used = resp.get("citations_used") or []

    cache.set("chat", ck, resp)

    proj_label = scope_key(proj_filter)
    dept_key = env("ACL_CLAIM_DEPARTMENTS_KEY", "departments")
    departments = (claims.get(dept_key, []) if claims else []) or []
    base=build_base(tenant_id, proj_label, path, claims.get("sub") if claims else None,
                    claims.get("roles",[]) if claims else [], claims.get("groups",[]) if claims else [],
                    departments,
                    req.query, sec_levels, len(acl_terms), request.state.req_id, request.state.trace_id, ip=(request.client.host if request.client else None), user_agent=request.headers.get("user-agent"))
    emit({**base,"decision":"allowed","latency_ms":resp["latency_ms"],"returned_doc_ids":list({r.get("doc_id") for r in resp["results"] if r.get("doc_id")})[:10],
          "citations_used":used})
    REQ_COUNT.labels(path,"200").inc()
    return resp

@app.post("/events/ux")
def ux(ev: UXEvent, authorization: Optional[str]=Header(default=None)):
    claims=decode_token(authorization)
    tenant_id,_=tenant_project_from_claims(claims)
    enforce_rate_limit(f"{tenant_id}:{claims.get('sub','anon') if claims else 'anon'}:/events/ux")
    append_event(ev)
    return {"status":"ok"}
