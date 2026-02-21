from pymilvus import connections, FieldSchema, CollectionSchema, DataType, Collection, utility
from src.common.config import env

def connect():
    connections.connect(host=env("MILVUS_HOST"), port=env("MILVUS_PORT"))

def ensure_entity_collection():
    connect()
    name = env("MILVUS_ENTITY_COLLECTION")
    dim = int(env("MILVUS_ENTITY_DIM", env("MILVUS_DIM","768")))
    if utility.has_collection(name):
        return Collection(name)

    fields = [
        FieldSchema("pk", DataType.INT64, is_primary=True, auto_id=True),
        FieldSchema("tenant_id", DataType.VARCHAR, max_length=32),
        FieldSchema("project_id", DataType.VARCHAR, max_length=64),
        FieldSchema("entity_label", DataType.VARCHAR, max_length=32),
        FieldSchema("entity_key", DataType.VARCHAR, max_length=128),
        FieldSchema("text", DataType.VARCHAR, max_length=2048),
        FieldSchema("embedding", DataType.FLOAT_VECTOR, dim=dim)
    ]
    col = Collection(name, CollectionSchema(fields, description="entity cards embeddings"))
    col.create_index("embedding", {"index_type":"HNSW","metric_type":"IP","params":{"M":16,"efConstruction":200}})
    col.create_index("project_id", {"index_type":"INVERTED"})
    col.create_index("tenant_id", {"index_type":"INVERTED"})
    col.load()
    return col
