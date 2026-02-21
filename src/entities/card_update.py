from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from neo4j import GraphDatabase

from src.common.config import env
from src.entities.schema import key_prop
from src.indexers.es_setup import es_client
from src.indexers.milvus_entity_index import replace_entity_cards
from src.security.access_control import SEC_ORDER


def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))


def _sec_rank(sec: str | None) -> int:
    if not sec:
        return 0
    try:
        return SEC_ORDER.index(sec)
    except ValueError:
        return 0


def _more_restrictive(a: str | None, b: str | None) -> str:
    """Pick the more restrictive (higher rank) security level."""
    if not a:
        return b or "low"
    if not b:
        return a
    return a if _sec_rank(a) >= _sec_rank(b) else b


def _merge_acl(existing: List[str] | None, new_acl: List[str] | None) -> List[str]:
    ex = [x for x in (existing or []) if x]
    nw = [x for x in (new_acl or []) if x]
    seen = set()
    out: List[str] = []
    for x in ex + nw:
        if x in seen:
            continue
        seen.add(x)
        out.append(x)
    return out


def _get_doc(es, project_id: str, doc_id: str) -> Optional[Dict[str, Any]]:
    r = es.get(index=env("ES_DOC_INDEX"), id=doc_id, routing=project_id, ignore=[404])
    if not r or not r.get("found"):
        return None
    return r.get("_source") or None


def _get_entity_doc(es, project_id: str, entity_id: str) -> Optional[Dict[str, Any]]:
    r = es.get(index=env("ES_ENTITY_INDEX"), id=entity_id, routing=project_id, ignore=[404])
    if not r or not r.get("found"):
        return None
    return r.get("_source") or None


def update_entity_card_after_approval(
    *,
    tenant_id: str,
    project_id: str,
    doc_id: str,
    entity_label: str,
    entity_key: str,
):
    """Best-effort entity-card refresh when a softlink is approved.

    Updates:
      - ES entity index (name/aliases/desc + security/acl)
      - Milvus entity card embedding
      - Neo4j entity node (approval_count / last_approved_at)
    """
    es = es_client()
    doc = _get_doc(es, project_id, doc_id)
    if not doc:
        return False

    doc_title = (doc.get("title") or "").strip()
    doc_type = (doc.get("doc_type") or "").strip()
    doc_sec = (doc.get("security_level") or "low").strip()
    doc_acl = doc.get("acl") or []
    if not isinstance(doc_acl, list):
        doc_acl = []

    # Pull evidence/why + existing entity props from Neo4j
    drv = _drv()
    why = ""
    evidence_spans: List[str] = []
    neo_name = ""
    neo_aliases = ""
    neo_desc = ""
    neo_sec = None
    neo_acl: List[str] = []
    with drv.session() as s:
        # Relationship evidence
        q = f"""
        MATCH (d:Document {{tenant_id:$tid, project_id:$pid, doc_id:$doc}})
        MATCH (d)-[r:SUGGESTS_LINK]->(e:{entity_label} {{tenant_id:$tid}})
        WHERE r.key = $ekey
        RETURN r.why as why,
               r.evidence_spans as evidence_spans,
               r.evidence_span as evidence_span,
               e.name as name,
               e.aliases as aliases,
               e.desc as desc,
               e.security_level as security_level,
               e.acl as acl
        """
        rec = s.run(q, tid=tenant_id, pid=project_id, doc=doc_id, ekey=entity_key).single()
        if rec:
            why = (rec.get("why") or "")[:500]
            evs = rec.get("evidence_spans") or []
            if not isinstance(evs, list):
                evs = []
            legacy = rec.get("evidence_span")
            evidence_spans = [str(x) for x in evs if x] or ([str(legacy)] if legacy else [])
            evidence_spans = [x[:500] for x in evidence_spans][:3]

            neo_name = (rec.get("name") or "")
            neo_aliases = (rec.get("aliases") or "")
            neo_desc = (rec.get("desc") or "")
            neo_sec = rec.get("security_level")
            acl_raw = rec.get("acl") or []
            neo_acl = acl_raw if isinstance(acl_raw, list) else []

    drv.close()

    entity_id = f"{entity_label}::{entity_key}"
    existing = _get_entity_doc(es, project_id, entity_id)

    name = (existing.get("name") if existing else None) or neo_name or entity_key
    aliases = (existing.get("aliases") if existing else None) or neo_aliases or ""
    desc_existing = (existing.get("desc") if existing else None) or neo_desc or ""
    sec_existing = (existing.get("security_level") if existing else None) or neo_sec
    acl_existing = (existing.get("acl") if existing else None) or neo_acl
    if not isinstance(acl_existing, list):
        acl_existing = []

    # Build new context block
    ctx_lines = []
    if doc_title:
        ctx_lines.append(f"Approved link from: {doc_title} ({doc_id})")
    else:
        ctx_lines.append(f"Approved link from document: {doc_id}")
    if doc_type:
        ctx_lines.append(f"doc_type: {doc_type}")
    if why:
        ctx_lines.append(f"why: {why}")
    for sp in evidence_spans:
        ctx_lines.append(f"- evidence: {sp}")
    ctx = "\n".join(ctx_lines).strip()

    desc = desc_existing or ""
    if ctx and (ctx not in desc):
        desc = (desc.rstrip() + "\n\n" + ctx).strip() if desc else ctx
    desc = desc[:1800]

    out_sec = _more_restrictive(sec_existing, doc_sec)
    out_acl = _merge_acl(acl_existing, doc_acl)

    # 1) ES entity index (strict mapping!)
    es.index(
        index=env("ES_ENTITY_INDEX"),
        id=entity_id,
        routing=project_id,
        document={
            "tenant_id": tenant_id,
            "project_id": project_id,
            "security_level": out_sec,
            "acl": out_acl,
            "entity_id": entity_id,
            "entity_label": entity_label,
            "key": entity_key,
            "name": str(name)[:300],
            "aliases": str(aliases)[:800],
            "desc": str(desc)[:1800],
        },
    )

    # 2) Milvus entity card embedding
    card_text = (
        f"{entity_label} {entity_key}\n"
        f"name: {name}\n"
        f"aliases: {aliases}\n\n"
        f"{desc}"
    )[:2000]
    replace_entity_cards([
        {
            "tenant_id": tenant_id,
            "project_id": project_id,
            "entity_label": entity_label,
            "entity_key": entity_key,
            "text": card_text,
        }
    ])

    # 3) Neo4j entity node approval counters + security/acl union
    ts = int(time.time())
    drv2 = _drv()
    with drv2.session() as s:
        kprop = key_prop(entity_label)
        # load current ACL + sec for safe union/max
        rec = s.run(
            f"MATCH (e:{entity_label} {{tenant_id:$tid, {kprop}:$key}}) RETURN e.acl as acl, e.security_level as sec",
            tid=tenant_id,
            key=entity_key,
        ).single()
        cur_acl = rec.get("acl") if rec else []
        if not isinstance(cur_acl, list):
            cur_acl = []
        cur_sec = rec.get("sec") if rec else None
        merged_acl = _merge_acl(cur_acl, out_acl)
        merged_sec = _more_restrictive(cur_sec, out_sec)

        s.run(
            f"""
            MERGE (e:{entity_label} {{tenant_id:$tid, {kprop}:$key}})
            SET e.last_approved_at=$ts,
                e.last_approved_doc_id=$doc,
                e.approval_count=coalesce(e.approval_count,0)+1,
                e.security_level=$sec,
                e.acl=$acl,
                e.updated_at=$ts
            """,
            tid=tenant_id,
            key=entity_key,
            ts=ts,
            doc=doc_id,
            sec=merged_sec,
            acl=merged_acl,
        )
    drv2.close()

    return True
