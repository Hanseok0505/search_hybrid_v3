from functools import lru_cache
from typing import Any, Dict, Optional

from src.common.config import env
from src.common.policy_loader import load_yaml_with_project_override

DEFAULT_RULES_PATH = "config/taxonomy_rules.yaml"

@lru_cache(maxsize=64)
def _load(project_id: Optional[str]) -> Dict[str, Any]:
    path = env("TAXONOMY_RULES_PATH", DEFAULT_RULES_PATH)
    return load_yaml_with_project_override(path, project_id)

def classify_taxonomy(doc: dict) -> dict:
    project_id = doc.get("project_id")
    rules = _load(project_id)
    title = (doc.get("title","") or "")
    body = (doc.get("body","") or "")
    text = (title + "\n" + body)[:8000]

    for r in rules.get("rules",[]):
        if any(k in text for k in r.get("any_keywords",[])):
            return {"taxonomy": r["doc_type"], "doc_type": r["doc_type"], "confidence": float(r.get("confidence",0.7))}
    d = rules.get("default", {"doc_type":"unknown","confidence":0.5})
    return {"taxonomy": d["doc_type"], "doc_type": d["doc_type"], "confidence": float(d.get("confidence",0.5))}
