from __future__ import annotations

import os
from typing import Optional, Tuple

from src.common.redis_cache import cache
from src.common.config import env_bool


def _key(tenant_id: str, project_scope: str) -> dict:
    return {"tenant_id": str(tenant_id or ""), "project_scope": str(project_scope or ""), "v": 2}


def get_min_window_days(tenant_id: str, project_scope: str) -> Optional[int]:
    """Return learned minimum time-window days for this (tenant, scope) if any.

    Meaning:
    - If planner suggests a window smaller than this, we raise it to this value.
    - This protects against planner over-aggressive recency filters.
    """
    if not env_bool("TIME_WINDOW_LEARNED_MIN_ENABLED", "true"):
        return None
    obj = cache.get("time_window_min", _key(tenant_id, project_scope))
    if isinstance(obj, dict):
        v = obj.get("min_days")
        try:
            v_i = int(v)
            if v_i > 0:
                return v_i
        except Exception:
            return None
    return None


def bump_min_window_days(tenant_id: str, project_scope: str, new_min_days: int) -> Optional[int]:
    """Increase the learned minimum window days (monotonic).

    Returns the updated value.
    """
    if not env_bool("TIME_WINDOW_LEARNED_MIN_ENABLED", "true"):
        return None
    try:
        new_min_days = int(new_min_days)
    except Exception:
        return None
    if new_min_days <= 0:
        return None

    cur = get_min_window_days(tenant_id, project_scope) or 0
    upd = max(cur, new_min_days)

    # Keep it bounded (10 years)
    upd = min(upd, int(os.getenv("TIME_WINDOW_MAX_DAYS", "3650")))

    cache.set(
        "time_window_min",
        _key(tenant_id, project_scope),
        {"min_days": upd},
        ttl=int(os.getenv("CACHE_TTL_TIME_WINDOW_MIN", str(60 * 60 * 24 * 7))),  # default 7 days
    )
    return upd


def apply_learned_min(plan_days: Optional[int], tenant_id: str, project_scope: str) -> Tuple[Optional[int], dict]:
    """Apply learned min-days gate to planner suggestion."""
    dbg = {"applied": False, "learned_min": None}
    if plan_days is None:
        return None, dbg
    try:
        plan_days_i = int(plan_days)
    except Exception:
        return None, dbg
    if plan_days_i <= 0:
        return None, dbg

    learned = get_min_window_days(tenant_id, project_scope)
    if learned and plan_days_i < learned:
        dbg["applied"] = True
        dbg["learned_min"] = learned
        return learned, dbg
    return plan_days_i, dbg
