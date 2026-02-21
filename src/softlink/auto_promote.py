from src.softlink.policy import should_auto_approve
from src.softlink.admin_store import promote_to_hardlink
from src.softlink.audit import audit_softlink_action
from src.entities.card_update import update_entity_card_after_approval

def auto_promote(tenant_id: str, project_id: str, doc_id: str, suggestions: list[dict], reviewer: str = "auto"):
    promoted = []
    for s in (suggestions or []):
        evs = s.get("evidence_spans") or []
        if not evs and s.get("evidence_span"):
            evs = [s.get("evidence_span")]
        evidence_text = " ".join([str(x) for x in evs if x])[:900]

        if should_auto_approve(float(s.get("confidence", 0)), evidence_text, label=s.get("label"), project_id=project_id):
            st = promote_to_hardlink(tenant_id, project_id, doc_id, s["label"], s["key"], reviewer)
            if st:
                try:
                    update_entity_card_after_approval(
                        tenant_id=tenant_id,
                        project_id=project_id,
                        doc_id=doc_id,
                        entity_label=s["label"],
                        entity_key=s["key"],
                    )
                except Exception:
                    pass
                audit_softlink_action(
                    tenant_id, project_id, reviewer, "auto_approve", doc_id, s["label"], s["key"],
                    confidence=s.get("confidence"), endpoint="/softlinks/auto_promote"
                )
                promoted.append({"label": s["label"], "key": s["key"], "confidence": s.get("confidence")})
    return promoted
