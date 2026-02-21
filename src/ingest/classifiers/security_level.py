import re
from functools import lru_cache
from typing import Any, Dict, Optional

from src.common.config import env
from src.common.policy_loader import load_yaml_with_project_override
from src.security.masking import PII_PATTERNS

DEFAULT_RULES_PATH = "config/security_rules.yaml"

@lru_cache(maxsize=64)
def _load(project_id: Optional[str]) -> Dict[str, Any]:
    path = env("SECURITY_RULES_PATH", DEFAULT_RULES_PATH)
    return load_yaml_with_project_override(path, project_id)

def classify_security_level(doc: dict) -> dict:
    project_id = doc.get("project_id")
    rules = _load(project_id)
    title = (doc.get("title","") or "")
    body = (doc.get("body","") or "")
    text = (title + "\n" + body)[:8000]

    # PII pattern triggers critical
    for k,rx in PII_PATTERNS.items():
        if rx.search(text):
            return {"security_level":"critical","confidence":0.98,"reason":f"pii:{k}"}

    for lvl in rules.get("levels",[]):
        kws = lvl.get("any_keywords",[])
        if any(k in text for k in kws):
            return {"security_level":lvl["name"],"confidence":float(lvl.get("confidence",0.7)),"reason":"keyword"}

    d = rules.get("default",{"name":"low","confidence":0.6})
    return {"security_level":d["name"],"confidence":float(d.get("confidence",0.6)),"reason":"default"}
