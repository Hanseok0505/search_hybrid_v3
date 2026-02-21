import time
import json
import os
from src.pipeline.queue_store import OutboxEvent
from src.common.config import env, env_bool
from src.common.ids import doc_bucket
from src.indexers.chunk_builder import build_chunk_docs
from src.indexers.es_setup import es_client
from src.indexers.es_index import bulk_index
from src.indexers.milvus_setup import ensure_collection, partition_name
from src.common.embedder import Embedder
from src.indexers.neo4j_upsert import upsert_project_and_docs
from src.indexers.neo4j_links import link_signals
from src.search.graph_expand import approved_softlinks_for_docs

from src.softlink.candidate_pool_v2 import build_candidates
from src.softlink.recommender import recommend_softlinks
from src.softlink.store import upsert_softlinks
from src.softlink.auto_promote import auto_promote

REQUIRED_TARGETS = ["es_doc","es_chunk","milvus","neo4j","softlink"]


def build_chunks(doc: dict) -> list[dict]:
    # Backward compatible wrapper
    return build_chunk_docs(doc)


def _load_doc(ev: OutboxEvent) -> dict:
    """Load full document payload.

    For scalability, queue events should carry payload_uri (object_store URI).
    If payload_uri is present, it is preferred (payload may be a small metadata stub).
    """
    if ev.payload_uri:
        from src.storage.object_store import get_object
        raw = get_object(ev.payload_uri)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return json.loads(raw.decode("utf-8", errors="ignore"))
    if ev.payload:
        return ev.payload
    raise RuntimeError("event has no payload or payload_uri")


def apply_event(ev: OutboxEvent):
    es = es_client()

    try:
        if ev.op == "delete":
            es.delete(index=env("ES_DOC_INDEX"), id=ev.entity_id, routing=ev.project_id, ignore=[404])

            es.delete_by_query(index=env("ES_CHUNK_INDEX"), routing=ev.project_id,
                               query={"term":{"doc_id": ev.entity_id}}, refresh=env_bool("ES_REFRESH_ON_WRITE","false"))

            col = ensure_collection()
            pname = partition_name(ev.tenant_id, ev.project_id)
            if col.has_partition(pname):
                col.load(partition_names=[pname])
                col.delete(expr=f'doc_id == "{ev.entity_id}"', partition_name=pname)
                col.flush()

            # Neo4j delete: soft-delete recommended, but for MVP hard delete
            from neo4j import GraphDatabase
            drv = GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))
            with drv.session() as s:
                s.run("MATCH (d:Document {tenant_id:$tid, doc_id:$doc}) DETACH DELETE d", tid=ev.tenant_id, doc=ev.entity_id)
            drv.close()


        else:
            doc = _load_doc(ev)
            if not doc:
                raise RuntimeError("upsert without payload")

            # Documents may be unscoped (no project_id) or multi-scoped (project_ids).
            # We still need a primary project_id for routing/partitioning.
            project_ids = doc.get("project_ids") or []
            primary_pid = doc.get("project_id") or ev.project_id or (project_ids[0] if project_ids else None) or env("DEFAULT_PROJECT_ID", "GLOBAL")
            doc["project_id"] = primary_pid
            doc["project_ids"] = project_ids or None

            # 1) ES doc upsert
            es.index(index=env("ES_DOC_INDEX"), id=doc["doc_id"], document=doc, routing=doc["project_id"])

            # 2) chunks replace (delete then insert)
            es.delete_by_query(index=env("ES_CHUNK_INDEX"), routing=doc["project_id"],
                               query={"term":{"doc_id": doc["doc_id"]}}, refresh=env_bool("ES_REFRESH_ON_WRITE","false"))
            chunks = build_chunks(doc)
            bulk_index(env("ES_CHUNK_INDEX"), chunks, routing_field="project_id")

            # 3) Milvus replace
            col = ensure_collection()
            pname = partition_name(ev.tenant_id, doc["project_id"])
            if not col.has_partition(pname):
                col.create_partition(pname)
            col.load(partition_names=[pname])
            col.delete(expr=f'doc_id == "{doc["doc_id"]}"', partition_name=pname)

            emb = Embedder()
            vecs = emb.embed([c["chunk_text"] for c in chunks])

            buckets = int(env("MILVUS_DOC_BUCKETS","1024"))
            data = [
                [c["chunk_id"] for c in chunks],
                [c["doc_id"] for c in chunks],
                [doc_bucket(c["doc_id"], buckets) for c in chunks],
                [c["project_id"] for c in chunks],
                [c["doc_type"] for c in chunks],
                [c["security_level"] for c in chunks],
                [int(time.time()) for _ in chunks],
                vecs.tolist()
            ]
            col.insert(data, partition_name=pname)
            col.flush()

            # 4) Neo4j upsert + hard-link signals
            upsert_project_and_docs({"tenant_id": ev.tenant_id, "project_id": doc["project_id"]}, [doc])
            link_signals(ev.tenant_id, doc["project_id"], doc["doc_id"], doc.get("refs", {}))

            # 5) LLM softlink (best-effort but tracked)
            should_softlink = (
                doc.get("extract_meta", {}).get("dp_used", False) or
                doc.get("doc_type") in ["weekly_report","meeting_minutes","rfi","change_order","ncr"]
            ) and (len(doc.get("refs", {})) < 2)

            if should_softlink:
                # Use worker service account ACL if provided; intersect with doc ACL for safety
                doc_acl = doc.get("acl", []) or []
                raw_worker_acl = os.getenv("WORKER_ACL_TERMS", "").strip()
                worker_acl = [x.strip() for x in raw_worker_acl.split(",") if x.strip()] if raw_worker_acl else doc_acl
                eff_acl = list(set(worker_acl).intersection(set(doc_acl))) or doc_acl
                cands = build_candidates(
                    query=((doc.get("title","") or "") + " " + (doc.get("summary","") or ""))[:300],
                    doc=doc,
                    tenant_id=ev.tenant_id,
                    project_id=ev.project_id,
                    acl_terms=eff_acl,
                    sec_levels=[doc.get("security_level","low")],
                    limit=int(env("SOFTLINK_MAX_CANDIDATES","120"))
                )
                suggestions = recommend_softlinks(doc, cands, model_name=env("LLM_MODEL"))
                upsert_softlinks(ev.tenant_id, ev.project_id, doc["doc_id"], suggestions)
                auto_promote(ev.tenant_id, ev.project_id, doc["doc_id"], suggestions, reviewer="auto")


    except Exception as e:
        # mark current target as FAILED? we don't know which; keep general
        raise