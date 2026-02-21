from src.indexers.milvus_entity_setup import ensure_entity_collection
from src.common.embedder import Embedder

def upsert_entity_cards(cards: list[dict]):
    if not cards:
        return
    col = ensure_entity_collection()
    emb = Embedder()
    vecs = emb.embed([c["text"] for c in cards])

    data = [
        [c["tenant_id"] for c in cards],
        [c["project_id"] for c in cards],
        [c["entity_label"] for c in cards],
        [c["entity_key"] for c in cards],
        [c["text"] for c in cards],
        vecs.tolist()
    ]
    col.insert(data)
    col.flush()


def replace_entity_cards(cards: list[dict]):
    """Replace existing entity-card embeddings for the given (tenant_id, project_id, label, key).

    Milvus does not support true upsert on non-primary keys; we delete by scalar fields and insert again.
    """
    if not cards:
        return
    col = ensure_entity_collection()

    # best-effort delete existing
    for c in cards:
        try:
            expr = (
                f'tenant_id == "{c["tenant_id"]}" and project_id == "{c["project_id"]}" '
                f'and entity_label == "{c["entity_label"]}" and entity_key == "{c["entity_key"]}"'
            )
            col.delete(expr=expr)
        except Exception:
            continue

    upsert_entity_cards(cards)
