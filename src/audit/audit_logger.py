import time
import hashlib
from typing import Any, Dict, List, Optional

from src.audit.worm_logger import write

def _h(s: str) -> str:
    return hashlib.sha256((s or "").encode()).hexdigest()[:16]

def build_base(
    tenant: str,
    project: str,
    endpoint: str,
    user: Optional[str],
    roles: List[str],
    groups: List[str],
    departments: List[str] | None,
    query: str,
    sec: List[str],
    acl_cnt: int,
    req_id: Optional[str],
    trace_id: Optional[str],
    ip: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> Dict[str, Any]:
    """Audit base schema (v2).

    - Keeps backward-compatible top-level fields (endpoint/user/roles/groups/req_id/trace_id)
    - Adds nested actor/request objects for a stable schema.
    """
    ts = int(time.time() * 1000)
    actor = {
        "id": user,
        "roles": roles or [],
        "groups": groups or [],
        "departments": departments or [],
    }
    req = {
        "endpoint": endpoint,
        "req_id": req_id,
        "trace_id": trace_id,
        "ip": ip,
        "user_agent": user_agent,
    }
    return {
        "schema_version": 2,
        "ts": ts,
        "tenant_id": tenant,
        "project_id": project,
        "endpoint": endpoint,
        "user": user,
        "roles": roles or [],
        "groups": groups or [],
        "departments": departments or [],
        "req_id": req_id,
        "trace_id": trace_id,
        "ip": ip,
        "user_agent": user_agent,
        "actor": actor,
        "request": req,
        "query_hash": _h(query),
        "sec_levels": sec,
        "acl_terms_count": int(acl_cnt or 0),
    }

def emit(event: dict):
    write({"audit": True, **event})

def emit_audit(event: dict):
    # convenience wrapper for custom events
    write({"audit": True, **event})
