from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel
from typing import Optional, List

from elasticsearch import Elasticsearch

from src.api.auth import decode_token, tenant_project_from_claims, acl_terms_from_claims, acl_bypass_from_claims
from src.common.config import env
from src.security.masking import mask_text
from src.security.acl_eval import is_permitted
from src.softlink.doc_view import get_doc_softlinks, get_doc_approved_links

router = APIRouter(prefix="/admin/docs", tags=["admin-docs"])


def _is_admin(claims: dict | None) -> bool:
    if not claims:
        return False
    roles = claims.get("roles", []) or []
    return ("admin" in roles) or ("pm" in roles)


def _es():
    return Elasticsearch(env("ES_URL"), basic_auth=(env("ES_USER"), env("ES_PASS")), request_timeout=60)


def _body_for_admin(body: str, lvl: str) -> tuple[str, bool]:
    if lvl == "critical":
        return "[REDACTED: CRITICAL CONTENT]", True
    max_chars = int(env("ADMIN_DOC_MAX_BODY_CHARS", "15000"))
    if lvl in ("confidential-high", "confidential"):
        max_chars = min(max_chars, int(env("ADMIN_DOC_MAX_BODY_CONF_CHARS", "8000")))
    out = (body or "")[:max_chars]
    return out, (len(body or "") > len(out))


class GetDocReq(BaseModel):
    # project_id is optional because documents may be unscoped or multi-scoped.
    project_id: Optional[str] = None
    project_ids: Optional[List[str]] = None
    doc_id: str

    include_softlinks: bool = True
    include_approved_links: bool = True
    softlink_status: str = "proposed"
    softlink_limit: int = 80


def _project_filter_clause(project_ids: list[str] | None) -> dict | None:
    pids = [str(x).strip() for x in (project_ids or []) if str(x).strip()]
    if not pids:
        return None
    return {
        "bool": {
            "should": [
                {"terms": {"project_id": pids}},
                {"terms": {"project_ids": pids}},
            ],
            "minimum_should_match": 1,
        }
    }


@router.post("/get")
def api_get_doc(req: GetDocReq, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)

    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")

    # If the token includes allowed_projects, enforce it when the caller requests project scoping.
    req_pids = [str(x) for x in (req.project_ids or []) if str(x).strip()]
    if req.project_id:
        req_pids = [req.project_id, *req_pids]
    if allowed_projects and req_pids:
        for pid in req_pids:
            if pid not in allowed_projects:
                raise HTTPException(403, "Project not allowed")

    # ACL enforcement (ABAC-aware)
    acl_terms = acl_terms_from_claims(claims)
    acl_bypass = acl_bypass_from_claims(claims)

    es = _es()

    # Avoid relying on routing (docs may be unscoped or multi-scoped).
    filters = [{"term": {"tenant_id": tenant_id}}, {"term": {"doc_id": req.doc_id}}]
    p_clause = _project_filter_clause(req_pids)
    if p_clause:
        filters.append(p_clause)

    q = {"query": {"bool": {"filter": filters}}, "size": 1}
    resp = es.search(index=env("ES_DOC_INDEX"), body=q)
    hits = (resp.get("hits") or {}).get("hits") or []
    if not hits:
        raise HTTPException(404, "document not found")

    src = hits[0].get("_source") or {}

    if bool(int(env("ADMIN_DOCS_ENFORCE_ACL", "1"))) and not acl_bypass:
        if not is_permitted(src.get("acl") or [], acl_terms, bypass=False):
            raise HTTPException(403, "Not permitted by ACL")

    lvl = src.get("security_level", "low")
    body = src.get("body", "") or ""
    body_out, truncated = _body_for_admin(body, lvl)
    body_out = mask_text(body_out)

    # Best-effort project id for linkage views
    pid_eff = req.project_id or src.get("project_id")
    if not pid_eff:
        pids2 = src.get("project_ids") or []
        pid_eff = (pids2[0] if isinstance(pids2, list) and pids2 else None) or env("DEFAULT_PROJECT_ID", "GLOBAL")

    out = {
        "doc_id": req.doc_id,
        "project_id": pid_eff,
        "title": src.get("title", "") or "",
        "doc_type": src.get("doc_type", "") or "",
        "security_level": lvl,
        "body": body_out,
        "body_truncated": truncated,
        "body_len": len(body),
        "meta": {
            "created_at": src.get("created_at"),
            "source_uri": src.get("source_uri"),
            "content_type": src.get("content_type"),
        },
        "refs": src.get("refs") or {},
        "signals": src.get("signals") or [],
        "acl": src.get("acl") or [],
    }

    if req.include_softlinks and pid_eff:
        out["softlinks"] = get_doc_softlinks(
            tenant_id=tenant_id,
            project_id=pid_eff,
            doc_id=req.doc_id,
            status=req.softlink_status,
            limit=req.softlink_limit,
        )

    if req.include_approved_links and pid_eff:
        out["approved_links"] = get_doc_approved_links(
            tenant_id=tenant_id,
            project_id=pid_eff,
            doc_id=req.doc_id,
            limit=80,
        )

    return out
