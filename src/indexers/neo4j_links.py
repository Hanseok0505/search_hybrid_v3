import os
import re
from functools import lru_cache
from typing import Any, Dict, Optional

from neo4j import GraphDatabase

from src.common.config import env
from src.common.policy_loader import load_yaml_with_project_override

SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

def _safe(s: str) -> str:
    if not SAFE_NAME.match(s or ""):
        raise ValueError(f"Unsafe identifier: {s}")
    return s

def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

@lru_cache(maxsize=64)
def load_link_rules(project_id: Optional[str]) -> Dict[str, Any]:
    """Load link rules with optional per-project override.

    Default: config/link_rules.yaml (or LINK_RULES_PATH)
    Override: config/projects/{project_id}/link_rules.yaml
    """
    path = os.getenv("LINK_RULES_PATH","config/link_rules.yaml")
    return load_yaml_with_project_override(path, project_id)

def link_signals(tenant_id: str, project_id: str, doc_id: str, refs: dict):
    refs = refs or {}
    cfg = load_link_rules(project_id)
    rel_type = _safe(cfg.get("relationship","RELATES_TO"))

    drv = _drv()
    with drv.session() as s:
        s.run("MERGE (d:Document {tenant_id:$tid, doc_id:$doc}) SET d.project_id=$pid",
              tid=tenant_id, doc=doc_id, pid=project_id)

        for rule in (cfg.get("rules") or []):
            ref_key = rule.get("ref_key")
            val = refs.get(ref_key)
            if not val:
                continue

            label = _safe(rule.get("label"))
            prop = _safe(rule.get("prop"))

            s.run(f"""
              MERGE (e:{label} {{tenant_id:$tid, {prop}:$val}})
              SET e.project_id = $pid
              WITH e
              MATCH (d:Document {{tenant_id:$tid, doc_id:$doc}})
              MERGE (d)-[:{rel_type}]->(e)
            """, tid=tenant_id, pid=project_id, doc=doc_id, val=val)

        # composite rules
        for cr in (cfg.get("composite_rules") or []):
            when_all = cr.get("when_all_refs") or []
            if not when_all:
                continue
            if not all(refs.get(k) for k in when_all):
                continue

            label = _safe(cr.get("label"))
            props_map = cr.get("props") or {}
            # build SET props
            # MERGE by all props to avoid duplicates
            merge_parts=[]
            params={"tid":tenant_id,"pid":project_id,"doc":doc_id}
            for prop_name, ref_name in props_map.items():
                prop_name=_safe(prop_name)
                merge_parts.append(f"{prop_name}: ${prop_name}")
                params[prop_name]=refs.get(ref_name)
            merge_clause = ", ".join(merge_parts)

            s.run(f"""
              MERGE (e:{label} {{tenant_id:$tid, {merge_clause}}})
              SET e.project_id = $pid
              WITH e
              MATCH (d:Document {{tenant_id:$tid, doc_id:$doc}})
              MERGE (d)-[:{rel_type}]->(e)
            """, **params)

    drv.close()
