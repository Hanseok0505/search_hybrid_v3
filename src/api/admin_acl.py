from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel
from typing import List, Optional

from src.api.auth import decode_token, tenant_project_from_claims
from src.ops.deny_manager import add_deny, remove_deny, list_deny

router = APIRouter(prefix="/admin", tags=["admin"])


def _is_admin(roles):
    roles = roles or []
    # keep consistent with other admin endpoints
    return ("admin" in roles) or ("pm" in roles)


class DenyUpdateRequest(BaseModel):
    doc_id: str
    terms: List[str]
    propagate_chunks: bool = True
    update_graph: bool = True
    dry_run: bool = False


class DenyListRequest(BaseModel):
    doc_id: str


@router.post("/acl/deny/list")
def deny_list(req: DenyListRequest, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    if claims and not _is_admin(claims.get("roles", [])):
        raise HTTPException(403, "Admin role required")

    tenant_id, _allowed = tenant_project_from_claims(claims)
    return list_deny(tenant_id=tenant_id, doc_id=req.doc_id)


@router.post("/acl/deny/add")
def deny_add(req: DenyUpdateRequest, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    if claims and not _is_admin(claims.get("roles", [])):
        raise HTTPException(403, "Admin role required")

    tenant_id, _allowed = tenant_project_from_claims(claims)
    return add_deny(
        tenant_id=tenant_id,
        doc_id=req.doc_id,
        deny_terms=req.terms,
        propagate_chunks=bool(req.propagate_chunks),
        update_graph=bool(req.update_graph),
        dry_run=bool(req.dry_run),
    )


@router.post("/acl/deny/remove")
def deny_remove(req: DenyUpdateRequest, authorization: Optional[str] = Header(default=None)):
    claims = decode_token(authorization)
    if claims and not _is_admin(claims.get("roles", [])):
        raise HTTPException(403, "Admin role required")

    tenant_id, _allowed = tenant_project_from_claims(claims)
    return remove_deny(
        tenant_id=tenant_id,
        doc_id=req.doc_id,
        deny_terms=req.terms,
        propagate_chunks=bool(req.propagate_chunks),
        update_graph=bool(req.update_graph),
        dry_run=bool(req.dry_run),
    )
