from elasticsearch import helpers
from src.indexers.es_setup import es_client

def bulk_index(index_name: str, docs: list[dict], routing_field: str = "project_id"):
    es = es_client()
    actions=[]
    for d in docs:
        _id = d.get("doc_id") or d.get("chunk_id") or d.get("entity_id")
        actions.append({
            "_op_type":"index",
            "_index": index_name,
            "_id": _id,
            "_routing": d.get(routing_field),
            "_source": d
        })
    helpers.bulk(es, actions, request_timeout=120)
