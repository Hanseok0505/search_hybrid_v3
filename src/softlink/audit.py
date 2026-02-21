import time
import hashlib
from typing import Optional, List

from src.audit.audit_logger import emit_audit
from src.security.masking import mask_text
from src.softlink.policy import max_review_comment_chars

def audit_softlink_action(
    tenant_id: str,
    project_id: str,
    reviewer: str,
    action: str,
    doc_id: str,
    entity_label: str,
    entity_key: str,
    confidence: float | None = None,
    comment: str | None = None,
    endpoint: str = "/admin/softlinks/decide",
    roles: Optional[List[str]] = None,
    groups: Optional[List[str]] = None,
    req_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    ip: Optional[str] = None,
    user_agent: Optional[str] = None,
):
    """Emit a standardized softlink audit event (schema v2, backward compatible)."""
    ts = int(time.time() * 1000)
    payload = {
        "schema_version": 2,
        "ts": ts,
        "tenant_id": tenant_id,
        "project_id": project_id,
        "endpoint": endpoint,
        "user": reviewer,
        "roles": roles or [],
        "groups": groups or [],
        "req_id": req_id,
        "trace_id": trace_id,
        "ip": ip,
        "user_agent": user_agent,
        "actor": {"id": reviewer, "roles": roles or [], "groups": groups or []},
        "request": {"endpoint": endpoint, "req_id": req_id, "trace_id": trace_id, "ip": ip, "user_agent": user_agent},
        "action": action,
        "doc_id": doc_id,
        "entity_label": entity_label,
        "entity_key": entity_key,
        "confidence": confidence,
    }

    if comment:
        c = str(comment).strip()
        if c:
            c = c[:max_review_comment_chars(project_id=project_id)]
            payload["review_comment_len"] = len(c)
            payload["review_comment_hash"] = hashlib.sha256(c.encode("utf-8")).hexdigest()[:16]
            payload["review_comment_masked"] = mask_text(c)[:160]

    emit_audit(payload)
