import json, os
from elasticsearch import Elasticsearch
from src.common.config import env

def es_client():
    # if xpack.security.enabled=false, basic_auth is ignored by ES
    return Elasticsearch(env("ES_URL"), basic_auth=(env("ES_USER"), env("ES_PASS")), request_timeout=60)

def create_index(name: str, mapping_path: str):
    es = es_client()
    if es.indices.exists(index=name):
        return
    with open(mapping_path, "r", encoding="utf-8") as f:
        body = json.load(f)
    es.indices.create(index=name, **body)

def main():
    create_index(env("ES_DOC_INDEX"), "config/es_mapping_doc.json")
    create_index(env("ES_CHUNK_INDEX"), "config/es_mapping_chunk.json")
    create_index(env("ES_ENTITY_INDEX"), "config/es_mapping_entity.json")

    audit_idx = os.getenv("ES_AUDIT_INDEX","audit_index").strip()
    if audit_idx:
        create_index(audit_idx, "config/es_mapping_audit.json")

if __name__ == "__main__":
    main()
