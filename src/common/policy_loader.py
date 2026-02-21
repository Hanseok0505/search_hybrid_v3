from __future__ import annotations

import os
import re
from functools import lru_cache
from typing import Any, Dict, Optional

import yaml

# Where per-project policy overrides live.
# Example:
#   config/projects/PJT-2025-001/softlink_policy.yaml
#   config/projects/PJT-2025-001/extraction_policy.yaml
#
# Enable by setting POLICY_PROJECT_DIR (optional) or using default below.
DEFAULT_PROJECT_POLICY_DIR = "config/projects"

_SAFE_PROJECT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def project_policy_dir() -> str:
    d = os.getenv("POLICY_PROJECT_DIR", DEFAULT_PROJECT_POLICY_DIR)
    d = (d or "").strip() or DEFAULT_PROJECT_POLICY_DIR
    return d


def safe_project_id(project_id: Optional[str]) -> Optional[str]:
    if not project_id:
        return None
    pid = str(project_id).strip()
    if not pid:
        return None
    if _SAFE_PROJECT_ID.match(pid):
        return pid
    return None


def resolve_policy_path(default_path: str, project_id: Optional[str]) -> str:
    """Resolve policy path with optional per-project override.

    If an override exists at:
        {POLICY_PROJECT_DIR}/{project_id}/{basename(default_path)}
    we return that, else return default_path.
    """
    p = (default_path or "").strip()
    if not p:
        return p
    pid = safe_project_id(project_id)
    if not pid:
        return p

    base = project_policy_dir()
    bn = os.path.basename(p)
    cand = os.path.join(base, pid, bn)
    if os.path.exists(cand):
        return cand
    return p


@lru_cache(maxsize=256)
def _load_yaml_abs(abs_path: str) -> Dict[str, Any]:
    with open(abs_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_yaml(path: str) -> Dict[str, Any]:
    """Load YAML with caching (keyed by absolute path)."""
    p = (path or "").strip()
    if not p:
        return {}
    ap = os.path.abspath(p)
    return _load_yaml_abs(ap)


def load_yaml_with_project_override(default_path: str, project_id: Optional[str]) -> Dict[str, Any]:
    p = resolve_policy_path(default_path, project_id)
    return load_yaml(p)
