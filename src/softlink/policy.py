import os
import re
from functools import lru_cache
from typing import Any, Dict, Optional

import yaml

from src.common.config import env, env_bool
from src.common.policy_loader import load_yaml_with_project_override

DEFAULT_POLICY_PATH = "config/softlink_policy.yaml"


@lru_cache(maxsize=128)
def _load_yaml_policy(project_id: Optional[str]) -> Optional[Dict[str, Any]]:
    path = os.getenv("SOFTLINK_POLICY_PATH", DEFAULT_POLICY_PATH)
    path = (path or "").strip()
    if not path:
        return None
    try:
        # Supports per-project override via config/projects/{project_id}/softlink_policy.yaml
        return load_yaml_with_project_override(path, project_id) or {}
    except Exception:
        return None


def _env_default_policy() -> Dict[str, Any]:
    # Backward compatible defaults via env
    return {
        "auto_approve": {
            "enabled": env_bool("SOFTLINK_AUTO_APPROVE", "true"),
            "default_min_conf": float(env("SOFTLINK_AUTO_APPROVE_MIN_CONF", "0.92")),
            "default_max_per_label": int(env("SOFTLINK_MAX_PER_LABEL", "2")),
            "require_id_evidence": env_bool("SOFTLINK_AUTO_APPROVE_REQUIRE_ID_EVIDENCE", "true"),
            "id_patterns": [
                r"\bCO-\d{4}-\d+\b",
                r"\bNCR-\d{4}-\d+\b",
                r"\bRFI-\d{4}-\d+\b",
                r"\b[A-Z]-\d{3}\b",
                r"\bACT-[A-Z0-9-]+\b",
            ],
            "per_label": {},
        },
        "evidence": {
            "required": env_bool("SOFTLINK_EVIDENCE_REQUIRED", "true"),
            "max_per_suggestion": int(env("SOFTLINK_MAX_EVIDENCE_PER_SUGGESTION", "3")),
            "require_offset": env_bool("SOFTLINK_EVIDENCE_REQUIRE_OFFSET", "true"),
            "min_offset_ratio": float(env("SOFTLINK_EVIDENCE_MIN_OFFSET_RATIO", "0.72")),
        },
        "review": {
            "max_comment_chars": int(env("SOFTLINK_REVIEW_MAX_COMMENT_CHARS", "200")),
        },
        "sla": {
            "enabled": env_bool("SOFTLINK_SLA_ENABLED", "true"),
            "default_due_hours": int(env("SOFTLINK_SLA_DEFAULT_DUE_HOURS", "48")),
            "due_soon_hours": int(env("SOFTLINK_SLA_DUE_SOON_HOURS", "8")),
            "auto_expire_enabled": env_bool("SOFTLINK_SLA_AUTO_EXPIRE", "true"),
            "grace_hours": int(env("SOFTLINK_SLA_GRACE_HOURS", "72")),
            "per_label": {},
            "per_doc_type": {},
            "confidence_tiers": [],
        },
    }


@lru_cache(maxsize=128)
def _policy(project_id: Optional[str]) -> Dict[str, Any]:
    y = _load_yaml_policy(project_id)
    if y is None:
        return _env_default_policy()

    d = _env_default_policy()

    # fill missing sections
    for k, v in d.items():
        if k not in y:
            y[k] = v

    # fill missing auto_approve keys
    if "auto_approve" not in y:
        y["auto_approve"] = d["auto_approve"]
    else:
        for k, v in d["auto_approve"].items():
            y["auto_approve"].setdefault(k, v)

    # fill evidence/review
    y.setdefault("evidence", {})
    for k, v in d["evidence"].items():
        y["evidence"].setdefault(k, v)

    y.setdefault("review", {})
    for k, v in d["review"].items():
        y["review"].setdefault(k, v)

    # fill SLA
    y.setdefault("sla", {})
    for k, v in d["sla"].items():
        y["sla"].setdefault(k, v)

    return y


@lru_cache(maxsize=128)
def _compiled_id_patterns(project_id: Optional[str]):
    ap = (_policy(project_id).get("auto_approve") or {})
    pats = ap.get("id_patterns") or []
    out = []
    for p in pats:
        try:
            out.append(re.compile(p))
        except re.error:
            continue
    return out


def evidence_has_id(evidence_span: str, project_id: Optional[str] = None) -> bool:
    s = evidence_span or ""
    return any(rx.search(s) for rx in _compiled_id_patterns(project_id))


def _per_label_cfg(label: Optional[str], project_id: Optional[str]) -> Dict[str, Any]:
    ap = (_policy(project_id).get("auto_approve") or {})
    per = ap.get("per_label", {}) or {}
    return per.get(label, {}) if label else {}


def max_per_label(label: Optional[str] = None, project_id: Optional[str] = None) -> int:
    ap = (_policy(project_id).get("auto_approve") or {})
    per = _per_label_cfg(label, project_id)
    return int(per.get("max_per_label", ap.get("default_max_per_label", 2)))


def should_auto_approve(confidence: float, evidence_span: str, label: Optional[str] = None, project_id: Optional[str] = None) -> bool:
    ap = (_policy(project_id).get("auto_approve") or {})
    if not ap.get("enabled", True):
        return False
    per = _per_label_cfg(label, project_id)
    min_conf = float(per.get("min_conf", ap.get("default_min_conf", 0.92)))

    if float(confidence) < min_conf:
        return False

    if ap.get("require_id_evidence", True):
        # Evidence text should include an ID pattern
        return evidence_has_id(evidence_span, project_id=project_id)
    return True


def evidence_required(label: Optional[str] = None, project_id: Optional[str] = None) -> bool:
    ev = (_policy(project_id).get("evidence") or {})
    per = (ev.get("per_label") or {}).get(label, {}) if label else {}
    return bool(per.get("required", ev.get("required", True)))


def max_evidence_per_suggestion(label: Optional[str] = None, project_id: Optional[str] = None) -> int:
    ev = (_policy(project_id).get("evidence") or {})
    per = (ev.get("per_label") or {}).get(label, {}) if label else {}
    return int(per.get("max_per_suggestion", ev.get("max_per_suggestion", 3)))


def evidence_require_offset(label: Optional[str] = None, project_id: Optional[str] = None) -> bool:
    ev = (_policy(project_id).get("evidence") or {})
    per = (ev.get("per_label") or {}).get(label, {}) if label else {}
    return bool(per.get("require_offset", ev.get("require_offset", True)))


def evidence_min_offset_ratio(label: Optional[str] = None, project_id: Optional[str] = None) -> float:
    ev = (_policy(project_id).get("evidence") or {})
    per = (ev.get("per_label") or {}).get(label, {}) if label else {}
    return float(per.get("min_offset_ratio", ev.get("min_offset_ratio", 0.72)))


def max_review_comment_chars(project_id: Optional[str] = None) -> int:
    rv = (_policy(project_id).get("review") or {})
    return int(rv.get("max_comment_chars", 200))


def sla_enabled(project_id: Optional[str] = None) -> bool:
    return bool((_policy(project_id).get("sla") or {}).get("enabled", True))


def sla_due_soon_hours(project_id: Optional[str] = None) -> int:
    return int((_policy(project_id).get("sla") or {}).get("due_soon_hours", 8))


def sla_auto_expire_enabled(project_id: Optional[str] = None) -> bool:
    return bool((_policy(project_id).get("sla") or {}).get("auto_expire_enabled", True))


def sla_grace_hours(project_id: Optional[str] = None) -> int:
    return int((_policy(project_id).get("sla") or {}).get("grace_hours", 72))


def sla_due_hours(label: Optional[str] = None, doc_type: Optional[str] = None, confidence: Optional[float] = None, project_id: Optional[str] = None) -> int:
    """Compute due_hours given label/doc_type/confidence based on policy.

    Priority:
    - confidence_tiers (min_conf) override
    - per_label
    - per_doc_type
    - default_due_hours
    """
    sla = (_policy(project_id).get("sla") or {})

    # confidence tiers (highest first)
    tiers = sla.get("confidence_tiers") or []
    try:
        conf = float(confidence) if confidence is not None else None
    except Exception:
        conf = None
    if conf is not None and tiers:
        # sort by min_conf desc
        for t in sorted(tiers, key=lambda x: float(x.get("min_conf", 0)), reverse=True):
            try:
                if conf >= float(t.get("min_conf", 0)):
                    return int(t.get("due_hours", sla.get("default_due_hours", 48)))
            except Exception:
                continue

    if label:
        pl = (sla.get("per_label") or {}).get(label, {})
        if "due_hours" in pl:
            return int(pl.get("due_hours"))

    if doc_type:
        pd = (sla.get("per_doc_type") or {}).get(doc_type, {})
        if "due_hours" in pd:
            return int(pd.get("due_hours"))

    return int(sla.get("default_due_hours", 48))
