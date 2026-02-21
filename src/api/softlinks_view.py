from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel
from typing import Optional, Literal
from src.api.auth import decode_token, tenant_project_from_claims
from src.softlink.doc_view import get_doc_softlinks, get_doc_approved_links

router = APIRouter(prefix="/softlinks", tags=["softlinks"])

class DocSoftlinksReq(BaseModel):
    project_id: str
    doc_id: str
    status: Literal["proposed","approved","rejected","expired"] = "proposed"
    limit: int = 50

@router.post("/doc")
def doc_softlinks(req: DocSoftlinksReq, authorization: Optional[str]=Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    items = get_doc_softlinks(tenant_id, req.project_id, req.doc_id, status=req.status, limit=req.limit)
    return {"items": items}

class DocApprovedReq(BaseModel):
    project_id: str
    doc_id: str
    limit: int = 50

@router.post("/doc/approved")
def doc_approved(req: DocApprovedReq, authorization: Optional[str]=Header(default=None)):
    claims = decode_token(authorization)
    tenant_id, allowed_projects = tenant_project_from_claims(claims)
    if allowed_projects and req.project_id not in allowed_projects:
        raise HTTPException(403, "Project not allowed")
    items = get_doc_approved_links(tenant_id, req.project_id, req.doc_id, limit=req.limit)
    return {"items": items}
