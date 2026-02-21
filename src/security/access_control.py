from __future__ import annotations
from typing import List, Optional
from src.common.config import env

SEC_ORDER = ["public","low","confidential","confidential-high","critical"]

def _default_sec_levels() -> List[str]:
    raw = env("SEARCH_DEFAULT_SEC_LEVELS","low,public,confidential-high")
    return [x.strip() for x in raw.split(",") if x.strip()]

def allowed_sec_levels(claims: Optional[dict]) -> List[str]:
    """Determine user's maximum clearance and allowed security levels.
    Policy (MVP):
    - anonymous: public+low
    - role:pm: +confidential-high (+confidential)
    - role:admin: +critical
    """
    base = set(["public","low"])
    if not claims:
        return [x for x in SEC_ORDER if x in base]

    roles = set(claims.get("roles",[]) or [])
    if "pm" in roles or "admin" in roles:
        base.update(["confidential-high","confidential"])
    if "admin" in roles:
        base.add("critical")

    known = set(SEC_ORDER)
    base = base.intersection(known)

    # If env default is narrower, respect it as a cap (except admin-critical)
    allowed_default = set(_default_sec_levels()).intersection(known)
    if "admin" in roles:
        base = base.intersection(allowed_default.union({"critical"}))
    else:
        base = base.intersection(allowed_default)

    return [x for x in SEC_ORDER if x in base]

def normalize_requested_sec(requested: List[str], allowed: List[str]) -> List[str]:
    req = set([x.strip() for x in (requested or []) if x and x.strip()])
    if not req:
        return allowed
    return [x for x in SEC_ORDER if x in req and x in set(allowed)]
