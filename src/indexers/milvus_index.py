import time
from src.indexers.milvus_setup import ensure_collection, partition_name
from src.common.embedder import Embedder
from src.common.config import env
from src.common.ids import doc_bucket

def epoch(ds: str) -> int:
    # expects YYYY-MM-DD
    return int(time.mktime(time.strptime(ds, "%Y-%m-%d")))

def insert_chunks(chunks: list[dict]):
    if not chunks:
        return
    col = ensure_collection()
    pname = partition_name(chunks[0]["tenant_id"], chunks[0]["project_id"])
    if not col.has_partition(pname):
        col.create_partition(pname)
    col.load(partition_names=[pname])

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
      [epoch(c["created_at"][:10]) for c in chunks],
      vecs.tolist()
    ]
    col.insert(data, partition_name=pname)
    col.flush()
