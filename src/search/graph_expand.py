from neo4j import GraphDatabase
from src.common.config import env

def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

def approved_softlinks_for_docs(tenant_id: str, project_scope: str, doc_ids: list[str], limit: int = 50):
    q = """
    MATCH (d:Document {tenant_id:$tid})-[r:SUGGESTS_LINK]->(e)
    WHERE d.doc_id IN $doc_ids AND r.status='approved'
    RETURN d.doc_id as doc_id,
           collect(distinct labels(e)[0] + ":" + coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id,''))[0..$limit] as approved_links
    """
    drv = _drv()
    out = {}
    with drv.session() as s:
        for r in s.run(q, tid=tenant_id, doc_ids=doc_ids, limit=limit):
            out[r["doc_id"]] = r["approved_links"] or []
    drv.close()
    return out
