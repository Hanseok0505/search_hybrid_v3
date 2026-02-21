from neo4j import GraphDatabase
from src.common.config import env
from src.softlink.policy import sla_enabled, sla_due_hours
import time

def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

def _entity_key_prop(label: str) -> str:
    return {
        "Drawing": "drawing_no",
        "DrawingRevision": "rev_id",
        "ChangeOrder": "co_no",
        "NCR": "ncr_no",
        "RFI": "rfi_id",
        "Activity": "activity_id",
        "Subcontractor": "vendor_id",
        "Material": "material_id",
        "BIMElement": "elem_id"
    }.get(label, "key")

def upsert_softlinks(tenant_id: str, project_id: str, doc_id: str, suggestions: list[dict]):
    if not suggestions:
        return
    drv = _drv()
    with drv.session() as s:
        s.run(
            "MERGE (d:Document {tenant_id:$tid, doc_id:$doc}) SET d.project_id=$pid",
            tid=tenant_id, doc=doc_id, pid=project_id
        )

        now = int(time.time())
        for sug in suggestions:
            label = sug["label"]
            key = sug["key"]
            prop = _entity_key_prop(label)

            evs = sug.get("evidence_spans") or ([sug.get("evidence_span")] if sug.get("evidence_span") else [])
            ess = sug.get("evidence_starts") or ([sug.get("evidence_start")] if sug.get("evidence_start") is not None else [])
            ees = sug.get("evidence_ends") or ([sug.get("evidence_end")] if sug.get("evidence_end") is not None else [])

            ev0 = (evs[0] if evs else (sug.get("evidence_span") or ""))
            es0 = (ess[0] if ess else sug.get("evidence_start"))
            ee0 = (ees[0] if ees else sug.get("evidence_end"))

            created_at = int(sug.get("created_at") or now)
            due_at = None
            if sla_enabled(project_id=project_id):
                try:
                    dh = sla_due_hours(label=label, doc_type=sug.get("doc_type"), confidence=sug.get("confidence"), project_id=project_id)
                    due_at = int(created_at + (dh * 3600))
                except Exception:
                    due_at = None

            s.run(f"""
              MATCH (e:{label} {{tenant_id:$tid, {prop}:$key}})
              MATCH (d:Document {{tenant_id:$tid, doc_id:$doc}})
              MERGE (d)-[r:SUGGESTS_LINK {{label:$label, key:$key}}]->(e)
              SET r.confidence=$conf,
                  r.why=$why,
                  r.evidence_span=$ev0,
                  r.evidence_start=$es0,
                  r.evidence_end=$ee0,
                  r.evidence_spans=$evs,
                  r.evidence_starts=$ess,
                  r.evidence_ends=$ees,
                  r.model=$model,
                  r.updated_at=$ts,
                  r.created_at=coalesce(r.created_at,$ts),
                  r.due_at=coalesce(r.due_at,$due_at),
                  r.sla_state=coalesce(r.sla_state,'on_time'),
                  r.status=coalesce(r.status,'proposed')
            """, tid=tenant_id, doc=doc_id, label=label, key=key,
                 conf=sug["confidence"], why=sug.get("why",""),
                 ev0=ev0, es0=es0, ee0=ee0,
                 evs=evs, ess=ess, ees=ees,
                 model=sug.get("model"), ts=created_at, due_at=due_at)
    drv.close()
