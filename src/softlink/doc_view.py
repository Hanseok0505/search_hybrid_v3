from neo4j import GraphDatabase
from src.common.config import env

def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

def get_doc_softlinks(tenant_id: str, project_id: str, doc_id: str, status: str = "proposed", limit: int = 50):
    q = """
    MATCH (d:Document {tenant_id:$tid, project_id:$pid, doc_id:$doc})-[r:SUGGESTS_LINK]->(e)
    WHERE r.status = $status
    RETURN labels(e)[0] as entity_label,
           r.key as entity_key,
           r.confidence as confidence,
           r.why as why,
           r.evidence_span as evidence_span,
           r.evidence_start as evidence_start,
           r.evidence_end as evidence_end,
           r.evidence_spans as evidence_spans,
           r.evidence_starts as evidence_starts,
           r.evidence_ends as evidence_ends,
           r.review_comment as review_comment,
           r.model as model,
           r.created_at as created_at,
           r.status as status
    ORDER BY r.confidence DESC, r.created_at DESC
    LIMIT $limit
    """
    drv = _drv()
    items = []
    with drv.session() as s:
        for r in s.run(q, tid=tenant_id, pid=project_id, doc=doc_id, status=status, limit=limit):
            items.append(dict(r))
    drv.close()
    return items

def get_doc_approved_links(tenant_id: str, project_id: str, doc_id: str, limit: int = 50):
    q = """
    MATCH (d:Document {tenant_id:$tid, project_id:$pid, doc_id:$doc})-[:RELATES_TO]->(e)
    RETURN labels(e)[0] as entity_label,
           coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id,e.key) as entity_key
    LIMIT $limit
    """
    drv = _drv()
    items = []
    with drv.session() as s:
        for r in s.run(q, tid=tenant_id, pid=project_id, doc=doc_id, limit=limit):
            items.append({"entity_label": r["entity_label"], "entity_key": r["entity_key"]})
    drv.close()
    return items
