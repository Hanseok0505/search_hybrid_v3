import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.loaders.load_sample import load_all
from src.indexers.es_index import bulk_index
from src.indexers.milvus_index import insert_chunks
from src.indexers.neo4j_upsert import upsert_project_and_docs
from src.common.config import env
from src.indexers.chunk_builder import build_chunk_docs


def build_chunks(docs):
    out=[]
    for d in docs:
        out.extend(build_chunk_docs(d))
    return out

if __name__ == "__main__":
    data = load_all()
    project = data["project"]
    docs = data["documents"]

    upsert_project_and_docs(project, docs)
    bulk_index(env("ES_DOC_INDEX"), docs)
    chunks = build_chunks(docs)
    bulk_index(env("ES_CHUNK_INDEX"), chunks)
    insert_chunks(chunks)

    print("indexed sample")
