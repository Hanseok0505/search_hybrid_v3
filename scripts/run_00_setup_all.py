import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.indexers.es_setup import main as es
from src.indexers.milvus_setup import ensure_collection
from src.indexers.milvus_entity_setup import ensure_entity_collection
from src.indexers.neo4j_setup import main as neo

if __name__ == "__main__":
    es()
    ensure_collection()
    ensure_entity_collection()
    neo()
    print("setup done")
