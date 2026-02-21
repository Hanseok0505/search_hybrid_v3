import hashlib

def make_chunk_id(doc_id: str, start: int, end: int) -> str:
    return f"{doc_id}::[{start}-{end}]"

def doc_bucket(doc_id: str, buckets: int = 1024) -> int:
    h = hashlib.md5(doc_id.encode()).hexdigest()[:8]
    return int(h, 16) % buckets
