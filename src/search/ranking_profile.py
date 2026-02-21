from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Optional, Tuple, List

import yaml

from src.common.config import env, env_bool
from src.common.project_scope import scope_key, scope_type
from src.common.metrics import RANK_PROFILE_SELECTED


def _hash01(s: str) -> float:
    """Stable hash -> [0,1)."""
    h = hashlib.sha1((s or "").encode("utf-8")).hexdigest()[:8]
    v = int(h, 16)
    return float(v) / float(16 ** 8)


def _deep_update(dst: dict, src: dict) -> dict:
    for k, v in (src or {}).items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            dst[k] = _deep_update(dict(dst.get(k) or {}), v)
        else:
            dst[k] = v
    return dst


@lru_cache(maxsize=1)
def _load_config() -> Dict[str, Any]:
    path = os.getenv("RANKING_PROFILE_CONFIG") or "config/ranking_profiles.yaml"
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = yaml.safe_load(f) or {}
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _mode() -> str:
    return (os.getenv("RANKING_PROFILE_MODE") or "off").strip().lower()


def _ab_pct_b() -> float:
    try:
        return float(os.getenv("RANKING_PROFILE_AB_PCT_B") or 0.2)
    except Exception:
        return 0.2


def _seed() -> str:
    return (os.getenv("RANKING_PROFILE_SEED") or "rank_v1").strip()


def select_profile(
    *,
    tenant_id: str,
    project_ids: Optional[List[str]],
    user_id: Optional[str] = None,
    explicit_mode: Optional[str] = None,
) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    """Select ranking profile and return (name, params, debug).

    - mode=off: always uses A
    - mode=fixed: uses env RANKING_PROFILE_FIXED
    - mode=ab: deterministic assignment A/B based on (seed, tenant, scope, user)

    Per-project overrides apply only when project scope is a single project.
    """
    if not env_bool("RANKING_PROFILE_ENABLED", "true"):
        return "A", {}, {"enabled": False}

    cfg = _load_config()
    profiles = (cfg.get("profiles") or {}) if isinstance(cfg, dict) else {}
    overrides = (cfg.get("overrides") or {}) if isinstance(cfg, dict) else {}

    mode = (explicit_mode or _mode() or "off").strip().lower()
    stype = scope_type(project_ids)
    skey = scope_key(project_ids)
    uid = (user_id or "anon").strip() or "anon"

    # 1) choose profile name
    chosen = "A"
    if mode in ("off", "false", "disabled"):
        chosen = "A"
        mode_used = "off"
    elif mode == "fixed":
        chosen = (os.getenv("RANKING_PROFILE_FIXED") or "A").strip().upper() or "A"
        if chosen not in ("A", "B"):
            chosen = "A"
        mode_used = "fixed"
    elif mode == "ab":
        pct_b = max(0.0, min(1.0, _ab_pct_b()))
        key = f"{_seed()}|{tenant_id}|{skey}|{uid}"
        chosen = "B" if _hash01(key) < pct_b else "A"
        mode_used = "ab"
    else:
        chosen = "A"
        mode_used = "off"

    # 2) build params with overrides
    base = dict(profiles.get(chosen) or {}) if isinstance(profiles.get(chosen), dict) else {}
    # global override
    ov_g = (overrides.get("global") or {}) if isinstance(overrides.get("global"), dict) else {}
    if isinstance(ov_g.get(chosen), dict):
        base = _deep_update(base, ov_g.get(chosen) or {})
    # per-project override only when single
    if stype == "single" and project_ids:
        pid = str(project_ids[0])
        ov_p = (overrides.get(pid) or {}) if isinstance(overrides.get(pid), dict) else {}
        if isinstance(ov_p.get(chosen), dict):
            base = _deep_update(base, ov_p.get(chosen) or {})

    # 3) metrics
    try:
        RANK_PROFILE_SELECTED.labels(profile=chosen, scope_type=stype).inc()
    except Exception:
        pass

    dbg = {
        "enabled": True,
        "mode": mode_used,
        "profile": chosen,
        "scope_type": stype,
        "scope_key": skey,
    }
    return chosen, base, dbg
