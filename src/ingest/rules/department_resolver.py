from __future__ import annotations

import os
import re
from functools import lru_cache
from typing import Any, Dict, List, Optional

import yaml

from src.common.config import env
from src.common.term_catalog import canonicalize_list


def _uniq_keep(xs: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for x in xs or []:
        s = str(x or "").strip()
        if not s:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


@lru_cache(maxsize=1)
def _rules() -> Dict[str, Any]:
    """Load department resolver rules.

    File format (YAML):
    default: "ALL"
    rules:
      - match: "(?i)/SAFETY/"
        dept: "SAFETY"
      - match: "(?i)/PROCUREMENT/"
        dept: "PROCUREMENT"
      - match: "(?i)품질|QA|QC"
        dept: "QUALITY"
      - match: "(?i)회의록|minutes"
        dept: "PMO"
    """
    path = env("DEPARTMENT_RULES_PATH", "config/department_rules.yaml")
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {"default": env("DEFAULT_DEPARTMENT_ID", "ALL"), "rules": []}


def resolve_department_ids(source_path: str, filename: str, tika_meta: Optional[dict] = None) -> List[str]:
    """Resolve department identifiers for a document.

    Priority:
    1) upstream metadata keys in tika_meta (if any): departments/department/dept
    2) regex rules over (source_path + filename)
    3) DEFAULT_DEPARTMENT_ID fallback
    """
    tika_meta = tika_meta or {}

    # 1) metadata
    for k in ["departments", "department", "dept", "dept_id", "dept_ids"]:
        if k in tika_meta and tika_meta.get(k):
            v = tika_meta.get(k)
            if isinstance(v, list):
                ids = [str(x) for x in v if str(x).strip()]
                return _uniq_keep(canonicalize_list("departments", ids))
            if isinstance(v, str):
                s = v.strip()
                if s:
                    # allow comma-separated
                    parts = [p.strip() for p in s.split(",") if p.strip()]
                    return _uniq_keep(canonicalize_list("departments", parts))

    # 2) rule-based
    data = _rules()
    rules = data.get("rules") or []
    hay = f"{source_path}\n{filename}".strip()
    found: List[str] = []
    for r in rules:
        if not isinstance(r, dict):
            continue
        pat = str(r.get("match") or "").strip()
        dept = str(r.get("dept") or r.get("department") or "").strip()
        if not pat or not dept:
            continue
        try:
            if re.search(pat, hay):
                found.append(dept)
        except re.error:
            # treat as substring
            if pat in hay:
                found.append(dept)
    found = _uniq_keep(found)
    if found:
        return _uniq_keep(canonicalize_list("departments", found))

    # 3) default
    default_dept = str(data.get("default") or env("DEFAULT_DEPARTMENT_ID", "ALL")).strip() or "ALL"
    return _uniq_keep(canonicalize_list("departments", [default_dept]))


def dept_terms(dept_ids: List[str]) -> List[str]:
    """Convert department IDs to ACL terms using ACL_DEPT_PREFIX."""
    prefix = env("ACL_DEPT_PREFIX", "dept:").strip() or "dept:"
    return [f"{prefix}{d}" for d in _uniq_keep(dept_ids)]
