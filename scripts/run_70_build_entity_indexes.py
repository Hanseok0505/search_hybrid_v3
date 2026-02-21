from neo4j import GraphDatabase
import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.common.config import env
from src.indexers.es_index import bulk_index
from src.indexers.milvus_entity_index import upsert_entity_cards

def drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

def export_entities(tenant_id: str, project_id: str, limit: int = 2000):
    q = """
    MATCH (p:Project {project_id:$pid})-[:HAS_DOCUMENT]->(d:Document)
    WITH p
    // demo export: use existing nodes if any (Drawing/CO/NCR/RFI may be created by link_signals)
    MATCH (e)
    WHERE e.project_id = $pid AND e.tenant_id = $tid AND labels(e)[0] <> 'Document' AND labels(e)[0] <> 'Project'
    RETURN labels(e)[0] as label,
           coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id) as key,
           coalesce(e.title,e.name,e.scope,'') as name,
           coalesce(e.desc,'') as desc
    LIMIT $limit
    """
    out=[]
    d=drv()
    with d.session() as s:
        for r in s.run(q, tid=tenant_id, pid=project_id, limit=limit):
            if not r["key"]:
                continue
            out.append({
                "tenant_id": tenant_id,
                "project_id": project_id,
                "security_level": "confidential-high",
                "acl": ["role:pm","group:site-001"],
                "entity_id": f"{r['label']}::{r['key']}",
                "entity_label": r["label"],
                "key": r["key"],
                "name": r["name"] or "",
                "aliases": "",
                "desc": r["desc"] or r["name"] or ""
            })
    d.close()
    return out

if __name__ == "__main__":
    tenant_id = env("TENANT_ID")
    project_id = env("DEFAULT_PROJECT_ID")
    ents = export_entities(tenant_id, project_id)

    bulk_index(env("ES_ENTITY_INDEX"), ents, routing_field="project_id")
    cards = [{
        "tenant_id": e["tenant_id"],
        "project_id": e["project_id"],
        "entity_label": e["entity_label"],
        "entity_key": e["key"],
        "text": f"{e['entity_label']} {e['key']} {e['name']} {e['desc']}"
    } for e in ents]
    upsert_entity_cards(cards)

    print("entity indexes built:", len(ents))
