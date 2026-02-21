import csv, time
from typing import Dict, List, Any
from neo4j import GraphDatabase
from src.common.config import env
from src.entities.schema import key_prop
from src.indexers.es_index import bulk_index
from src.indexers.milvus_entity_index import upsert_entity_cards

def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

def upsert_entities(tenant_id: str, project_id: str, entities: List[Dict[str,Any]]):
    drv=_drv()
    with drv.session() as s:
        for e in entities:
            label = e["entity_label"]
            kprop = key_prop(label)
            key = e["key"]
            props = dict(e.get("props", {}))
            props.update({
                "tenant_id": tenant_id,
                "project_id": project_id,
                "security_level": e.get("security_level","confidential-high"),
                "acl": e.get("acl", ["role:pm"]),
                "updated_at": int(time.time())
            })
            s.run(f"""
              MERGE (x:{label} {{tenant_id:$tid, {kprop}:$key}})
              SET x += $props
            """, tid=tenant_id, key=key, props=props)
    drv.close()

def ingest_from_csv(path: str, tenant_id: str, project_id: str):
    entities=[]
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            label = (row.get("entity_label") or row.get("label") or "").strip()
            key = (row.get("key") or row.get("entity_key") or "").strip()
            if not label or not key:
                continue
            name = (row.get("name") or "").strip()
            desc = (row.get("desc") or row.get("description") or "").strip()
            aliases = (row.get("aliases") or "").strip()
            sec = (row.get("security_level") or "confidential-high").strip()
            acl_raw = (row.get("acl") or "role:pm").strip()
            acl = [x.strip() for x in acl_raw.split(",") if x.strip()]
            props = {k:v for k,v in row.items() if k not in ("entity_label","label","key","entity_key","name","desc","description","aliases","security_level","acl")}
            # also store name/desc fields
            if name: props["name"]=name
            if desc: props["desc"]=desc
            if aliases: props["aliases"]=aliases
            entities.append({"entity_label": label, "key": key, "props": props, "security_level": sec, "acl": acl})

    upsert_entities(tenant_id, project_id, entities)

    # build ES + Milvus entity indexes (cards)
    es_docs=[]
    cards=[]
    for e in entities:
        label=e["entity_label"]; key=e["key"]
        props=e.get("props",{})
        es_docs.append({
            "tenant_id": tenant_id,
            "project_id": project_id,
            "security_level": e.get("security_level","confidential-high"),
            "acl": e.get("acl", ["role:pm"]),
            "entity_id": f"{label}::{key}",
            "entity_label": label,
            "key": key,
            "name": props.get("name","") or props.get("title",""),
            "aliases": props.get("aliases",""),
            "desc": props.get("desc","") or props.get("scope","") or ""
        })
        cards.append({
            "tenant_id": tenant_id,
            "project_id": project_id,
            "entity_label": label,
            "entity_key": key,
            "text": f"{label} {key} {props.get('name','')} {props.get('desc','')} {props.get('aliases','')}".strip()[:2000]
        })

    bulk_index(env("ES_ENTITY_INDEX"), es_docs, routing_field="project_id")
    upsert_entity_cards(cards)
    return len(entities)
