from neo4j import GraphDatabase
from src.common.config import env

def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

def fetch_candidate_entities(tenant_id: str, project_id: str, acl_terms: list[str], sec_levels: list[str], limit: int = 300):
    q = """
    MATCH (p:Project {project_id:$pid})
    MATCH (p)-[*0..2]->(e)
    WHERE e.tenant_id = $tid
      AND labels(e)[0] <> 'Document'
      AND (e.acl IS NULL OR any(a IN e.acl WHERE a IN $acl))
      AND (e.security_level IS NULL OR e.security_level IN $sec)
    WITH e, labels(e)[0] as lbl
    RETURN lbl as label,
           coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id) as key,
           coalesce(e.title,e.name,e.scope,'') as desc
    LIMIT $limit
    """
    drv = _drv()
    out=[]
    with drv.session() as s:
        for r in s.run(q, tid=tenant_id, pid=project_id, acl=acl_terms, sec=sec_levels, limit=limit):
            if not r["key"]:
                continue
            out.append({"label": r["label"], "key": r["key"], "desc": r["desc"] or ""})
    drv.close()
    return out
