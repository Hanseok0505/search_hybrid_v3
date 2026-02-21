from __future__ import annotations

"""Intent-based ranking boost configuration.

We keep this module lightweight:
- YAML config file (optional)
- Optional per-project override via policy_loader

This does NOT change ACL enforcement. It only adjusts ranking boosts.
"""

from typing import Optional

from src.common.config import env
from src.common.policy_loader import load_yaml_with_project_override


def _cfg(project_id: Optional[str]) -> dict:
    path = env("INTENT_BOOST_CONFIG", "config/intent_boost.yaml")
    try:
        return load_yaml_with_project_override(path, project_id)
    except Exception:
        return {}


def abac_boost(intent: str | None, *, kind: str, base: float, project_id: Optional[str] = None) -> float:
    """Return ABAC ACL boost for a given intent.

    Args:
      intent: intent string (e.g., CODE_LOOKUP)
      kind: 'doc' or 'chunk'
      base: fallback value (from env/profile)
      project_id: optional single project id (if known) for per-project overrides

    Precedence:
      1) config[abac_acl_boost][kind][intent]
      2) config[abac_acl_boost][kind]['default']
      3) base
    """
    it = (intent or "").strip() or "default"
    k = (kind or "").strip().lower() or "doc"

    cfg = _cfg(project_id)
    ab = (cfg.get("abac_acl_boost") or {})
    sec = (ab.get(k) or {}) if isinstance(ab, dict) else {}

    val = sec.get(it)
    if val is None:
        val = sec.get("default")
    try:
        if val is None:
            return float(base)
        return float(val)
    except Exception:
        return float(base)
