"""Dangerous: deletes ES indices and (optionally) Milvus collections.

Usage:
  RESET_CONFIRM=YES python scripts/run_02_reset_all.py
"""
import os
from elasticsearch import Elasticsearch
from pymilvus import connections, utility
import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.common.config import env
from src.indexers.es_setup import main as es_setup

def main():
    if os.getenv("RESET_CONFIRM","") != "YES":
        raise SystemExit("Set RESET_CONFIRM=YES to proceed")

    es = Elasticsearch(env("ES_URL"), basic_auth=(env("ES_USER"), env("ES_PASS")), request_timeout=60)

    audit_idx = os.getenv("ES_AUDIT_INDEX","audit_index").strip()
    for idx in [env("ES_DOC_INDEX"), env("ES_CHUNK_INDEX"), env("ES_ENTITY_INDEX"), audit_idx]:
        try:
            if es.indices.exists(index=idx):
                es.indices.delete(index=idx)
                print("deleted ES index:", idx)
        except Exception as e:
            print("skip delete", idx, e)

    es_setup()
    print("recreated ES indices")

    if os.getenv("RESET_MILVUS","false").lower() in ("1","true","yes"):
        connections.connect(host=env("MILVUS_HOST"), port=env("MILVUS_PORT"))
        for col in [env("MILVUS_COLLECTION"), env("MILVUS_ENTITY_COLLECTION")]:
            try:
                if utility.has_collection(col):
                    utility.drop_collection(col)
                    print("dropped Milvus collection:", col)
            except Exception as e:
                print("skip drop", col, e)

if __name__ == "__main__":
    main()
