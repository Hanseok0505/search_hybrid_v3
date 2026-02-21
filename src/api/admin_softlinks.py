from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel
from typing import Optional, Literal, List

from src.api.auth import decode_token, tenant_project_from_claims
from src.softlink.admin_store import (
    list_softlinks,
    set_status,
    promote_to_hardlink,
    expire_old,
    assign_softlink,
    claim_next_softlink,
    softlink_stats,
    softlink_metrics,
)
from src.softlink.audit import audit_softlink_action
from src.softlink.preview import preview_snippet
from src.audit.audit_query import query_softlink_audit
from src.softlink.sla_tick import tick_sla
from src.entities.card_update import update_entity_card_after_approval

router = APIRouter(prefix="/admin/softlinks", tags=["admin-softlinks"])

def _is_admin(claims: dict | None) -> bool:
    if not claims:
        return False
    roles = claims.get("roles", []) or []
    return ("admin" in roles) or ("pm" in roles)

class ListReq(BaseModel):
    project_id: str
    status: Literal["proposed", "approved", "rejected", "expired"] = "proposed"
    limit: int = 50
    offset: int = 0
    assignee: Optional[str] = None
    unassigned_only: bool = False
    sla_state: Optional[str] = None

class DecisionReq(BaseModel):
    project_id: str
    doc_id: str
    entity_label: str
    entity_key: str
    action: Literal["approve", "reject", "expire"] = "approve"
    comment: Optional[str] = None

class BulkDecisionItem(BaseModel):
    doc_id: str
    entity_label: str
    entity_key: str
    action: Literal["approve", "reject", "expire"] = "approve"
    comment: Optional[str] = None

class BulkDecisionReq(BaseModel):
    project_id: str
    decisions: List[BulkDecisionItem]

class ExpireReq(BaseModel):
    project_id: str
    ttl_seconds: int = 604800

class PreviewReq(BaseModel):
    project_id: str
    doc_id: str
    entity_label: str
    entity_key: str
    window: int = 240


class MetricsReq(BaseModel):
    project_id: str
    days_back: int = 14


@router.post("/metrics")
def api_metrics(req: MetricsReq, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")
    return softlink_metrics(tenant_id, req.project_id, days_back=req.days_back)


class AuditReq(BaseModel):
    project_id: str
    doc_id: Optional[str] = None
    entity_label: Optional[str] = None
    entity_key: Optional[str] = None
    limit: int = 50
    days_back: int = 7

@router.post("/list")
def api_list(req: ListReq, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")
    return {
        "items": list_softlinks(
            tenant_id,
            req.project_id,
            req.status,
            req.limit,
            req.offset,
            assignee=req.assignee,
            unassigned_only=req.unassigned_only,
            sla_state=req.sla_state,
        )
    }


class AssignReq(BaseModel):
    project_id: str
    doc_id: str
    entity_label: str
    entity_key: str
    assignee: Optional[str] = None  # null/empty -> unassign


@router.post("/assign")
def api_assign(req: AssignReq, request: Request, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")

    reviewer = (claims.get("sub") if claims else None) or "admin"
    st = assign_softlink(
        tenant_id,
        req.project_id,
        req.doc_id,
        req.entity_label,
        req.entity_key,
        req.assignee,
        assigned_by=reviewer,
    )
    if st is None:
        raise HTTPException(404, "softlink not found or not proposed")

    audit_softlink_action(
        tenant_id,
        req.project_id,
        reviewer,
        "assign" if req.assignee else "unassign",
        req.doc_id,
        req.entity_label,
        req.entity_key,
        endpoint="/admin/softlinks/assign",
        roles=claims.get("roles",[]) if claims else [],
        groups=claims.get("groups",[]) if claims else [],
        req_id=getattr(request.state, "req_id", None),
        trace_id=getattr(request.state, "trace_id", None),
        ip=(request.client.host if request.client else None),
        user_agent=request.headers.get("user-agent"),
    )
    return {"assigned_to": st}


class ClaimReq(BaseModel):
    project_id: str
    label: Optional[str] = None


@router.post("/claim_next")
def api_claim_next(req: ClaimReq, request: Request, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")

    reviewer = (claims.get("sub") if claims else None) or "admin"
    row = claim_next_softlink(tenant_id, req.project_id, reviewer=reviewer, label_filter=req.label)
    if not row:
        return {"item": None}

    audit_softlink_action(
        tenant_id,
        req.project_id,
        reviewer,
        "claim",
        row.get("doc_id"),
        row.get("entity_label"),
        row.get("entity_key"),
        endpoint="/admin/softlinks/claim_next",
        roles=claims.get("roles",[]) if claims else [],
        groups=claims.get("groups",[]) if claims else [],
        req_id=getattr(request.state, "req_id", None),
        trace_id=getattr(request.state, "trace_id", None),
        ip=(request.client.host if request.client else None),
        user_agent=request.headers.get("user-agent"),
    )
    return {"item": row}


class SLATickReq(BaseModel):
    project_id: str


@router.post("/sla_tick")
def api_sla_tick(req: SLATickReq, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")
    return tick_sla(tenant_id, req.project_id)

@router.post("/decide")
def api_decide(req: DecisionReq, request: Request, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")

    reviewer = (claims.get("sub") if claims else None) or "admin"

    if req.action == "approve":
        st = promote_to_hardlink(
            tenant_id, req.project_id, req.doc_id, req.entity_label, req.entity_key, reviewer, comment=req.comment
        )
        if not st:
            raise HTTPException(404, "softlink not found")
        # Entity card auto update (ES/Milvus/Neo4j) on approval
        try:
            update_entity_card_after_approval(
                tenant_id=tenant_id,
                project_id=req.project_id,
                doc_id=req.doc_id,
                entity_label=req.entity_label,
                entity_key=req.entity_key,
            )
        except Exception:
            # best-effort
            pass
        audit_softlink_action(
            tenant_id, req.project_id, reviewer, "approve", req.doc_id, req.entity_label, req.entity_key,
            comment=req.comment, endpoint="/admin/softlinks/decide"
        )
        return {"status": st, "promoted": True}

    target_status = "rejected" if req.action == "reject" else "expired"
    st = set_status(
        tenant_id, req.project_id, req.doc_id, req.entity_label, req.entity_key, target_status, reviewer,
        comment=req.comment
    )
    if not st:
        raise HTTPException(404, "softlink not found")
    audit_softlink_action(
        tenant_id, req.project_id, reviewer, req.action, req.doc_id, req.entity_label, req.entity_key,
        comment=req.comment, endpoint="/admin/softlinks/decide",
        roles=claims.get("roles",[]) if claims else [],
        groups=claims.get("groups",[]) if claims else [],
        req_id=getattr(request.state, "req_id", None),
        trace_id=getattr(request.state, "trace_id", None),
        ip=(request.client.host if request.client else None),
        user_agent=request.headers.get("user-agent"),
    )
    return {"status": st, "promoted": False}

@router.post("/decide_bulk")
def api_decide_bulk(req: BulkDecisionReq, request: Request, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")
    reviewer = (claims.get("sub") if claims else None) or "admin"

    results = []
    counts = {"approved": 0, "rejected": 0, "expired": 0, "not_found": 0, "error": 0}

    for d in (req.decisions or [])[:200]:
        try:
            if d.action == "approve":
                st = promote_to_hardlink(
                    tenant_id, req.project_id, d.doc_id, d.entity_label, d.entity_key, reviewer, comment=d.comment
                )
                if not st:
                    counts["not_found"] += 1
                    results.append({"doc_id": d.doc_id, "entity_label": d.entity_label, "entity_key": d.entity_key, "ok": False, "status": None})
                    continue
                counts["approved"] += 1
                try:
                    update_entity_card_after_approval(
                        tenant_id=tenant_id,
                        project_id=req.project_id,
                        doc_id=d.doc_id,
                        entity_label=d.entity_label,
                        entity_key=d.entity_key,
                    )
                except Exception:
                    pass
                audit_softlink_action(
                    tenant_id, req.project_id, reviewer, "approve", d.doc_id, d.entity_label, d.entity_key,
                    comment=d.comment, endpoint="/admin/softlinks/decide_bulk"
                )
                results.append({"doc_id": d.doc_id, "entity_label": d.entity_label, "entity_key": d.entity_key, "ok": True, "status": "approved"})
                continue

            target_status = "rejected" if d.action == "reject" else "expired"
            st = set_status(
                tenant_id, req.project_id, d.doc_id, d.entity_label, d.entity_key, target_status, reviewer,
                comment=d.comment
            )
            if not st:
                counts["not_found"] += 1
                results.append({"doc_id": d.doc_id, "entity_label": d.entity_label, "entity_key": d.entity_key, "ok": False, "status": None})
                continue

            counts[target_status] += 1
            audit_softlink_action(
                tenant_id, req.project_id, reviewer, d.action, d.doc_id, d.entity_label, d.entity_key,
                comment=d.comment, endpoint="/admin/softlinks/decide_bulk"
            )
            results.append({"doc_id": d.doc_id, "entity_label": d.entity_label, "entity_key": d.entity_key, "ok": True, "status": target_status})
        except Exception as e:
            counts["error"] += 1
            results.append({"doc_id": d.doc_id, "entity_label": d.entity_label, "entity_key": d.entity_key, "ok": False, "error": str(e)[:180]})

    return {"counts": counts, "results": results}

@router.post("/expire_old")
def api_expire_old(req: ExpireReq, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")
    n = expire_old(tenant_id, req.project_id, ttl_seconds=req.ttl_seconds)
    return {"expired": n}

@router.post("/preview")
def api_preview(req: PreviewReq, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")
    out = preview_snippet(tenant_id, req.project_id, req.doc_id, req.entity_label, req.entity_key, window=req.window)
    if not out:
        raise HTTPException(404, "not found")
    return out


class StatsReq(BaseModel):
    project_id: str


@router.post("/stats")
def api_stats(req: StatsReq, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")
    return softlink_stats(tenant_id, req.project_id)

@router.post("/audit")
def api_audit(req: AuditReq, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    if not _is_admin(claims):
        raise HTTPException(403, "Admin role required")

    items = query_softlink_audit(
        tenant_id=tenant_id,
        project_id=req.project_id,
        doc_id=req.doc_id,
        entity_label=req.entity_label,
        entity_key=req.entity_key,
        limit=req.limit,
        days_back=req.days_back
    )
    return {"items": items}
