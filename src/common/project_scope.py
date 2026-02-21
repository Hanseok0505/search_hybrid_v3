from __future__ import annotations

import hashlib
from typing import List, Optional, Tuple


def _uniq_keep(xs: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for x in xs or []:
        x2 = str(x or "").strip()
        if not x2:
            continue
        if x2 in seen:
            continue
        seen.add(x2)
        out.append(x2)
    return out


def normalize_project_ids(project_id: Optional[str], project_ids: Optional[List[str]]) -> List[str]:
    """Normalize project scope inputs to a stable list.

    - Accepts either a single project_id or a list of project_ids.
    - Keeps order (first-seen), removes empties and duplicates.
    """
    xs: List[str] = []
    if project_ids:
        xs.extend([str(x) for x in project_ids if x is not None])
    elif project_id:
        xs.append(str(project_id))
    return _uniq_keep(xs)


def scope_type(project_ids: Optional[List[str]]) -> str:
    ids = _uniq_keep(list(project_ids or []))
    if not ids:
        return "none"
    if len(ids) == 1:
        return "single"
    return "multi"


def scope_key(project_ids: Optional[List[str]], *, max_len: int = 64) -> str:
    """Stable short identifier for (possibly multi) project scope.

    Used for cache partitioning and learned heuristics.
    """
    ids = _uniq_keep(list(project_ids or []))
    if not ids:
        return "global"
    if len(ids) == 1:
        return f"project:{ids[0]}"[:max_len]
    raw = ",".join(sorted(ids)).encode("utf-8")
    h = hashlib.sha1(raw).hexdigest()[:10]
    return f"projects:{h}"[:max_len]


def primary_project_id(project_ids: Optional[List[str]]) -> Optional[str]:
    ids = _uniq_keep(list(project_ids or []))
    return ids[0] if len(ids) == 1 else None


def build_effective_project_filter(
    requested: Optional[List[str]],
    allowed: Optional[List[str]],
    *,
    include_unassigned_in_project_scope: bool = False,
    include_unassigned_in_tenant_scope: bool = True,
) -> Tuple[Optional[List[str]], bool, bool]:
    """Compute effective project filter list and whether to include unassigned docs.

    Returns (project_filter_ids, include_unassigned, explicit_scope).

    - If the caller explicitly requests project IDs, we filter to those.
    - If not, but allowed projects exist, we filter to allowed projects.
    - If neither, no project filter is applied.
    """
    req = _uniq_keep(list(requested or []))
    allow = _uniq_keep(list(allowed or []))

    explicit = bool(req)
    if explicit:
        proj_filter = req
        include_unassigned = bool(include_unassigned_in_project_scope)
        return proj_filter, include_unassigned, True

    if allow:
        proj_filter = allow
        include_unassigned = bool(include_unassigned_in_tenant_scope)
        return proj_filter, include_unassigned, False

    return None, False, False
