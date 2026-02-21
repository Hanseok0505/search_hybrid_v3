from pymilvus import connections, FieldSchema, CollectionSchema, DataType, Collection, utility
from src.common.config import env

def connect():
    connections.connect(host=env("MILVUS_HOST"), port=env("MILVUS_PORT"))

def partition_name(tenant_id: str, project_id: str) -> str:
    safe = (tenant_id + "_" + project_id).replace(":","_").replace("/","_")
    return ("p_" + safe)[:64]

def ensure_collection():
    connect()
    name = env("MILVUS_COLLECTION")
    dim = int(env("MILVUS_DIM","768"))
    if utility.has_collection(name):
        return Collection(name)

    fields=[
      FieldSchema("chunk_pk", DataType.INT64, is_primary=True, auto_id=True),
      FieldSchema("chunk_id", DataType.VARCHAR, max_length=128),
      FieldSchema("doc_id", DataType.VARCHAR, max_length=128),
      FieldSchema("doc_bucket", DataType.INT16),
      FieldSchema("project_id", DataType.VARCHAR, max_length=64),
      FieldSchema("doc_type", DataType.VARCHAR, max_length=32),
      FieldSchema("security_level", DataType.VARCHAR, max_length=32),
      FieldSchema("created_at", DataType.INT64),
      FieldSchema("embedding", DataType.FLOAT_VECTOR, dim=dim)
    ]
    col = Collection(name, CollectionSchema(fields, description="chunks embeddings"))
    col.create_index("embedding", {"index_type":"HNSW","metric_type":"IP","params":{"M":16,"efConstruction":200}})
    col.create_index("project_id", {"index_type":"INVERTED"})
    col.create_index("security_level", {"index_type":"INVERTED"})
    col.create_index("doc_bucket", {"index_type":"INVERTED"})
    col.load()
    return col
