def rrf_fuse(es_hits, vec_hits, k=60, topk=10, es_w=1.0, vec_w=1.0):
    """Return ranked ids only (backward compatible)."""
    return [x["id"] for x in rrf_fuse_with_scores(es_hits, vec_hits, k=k, topk=topk, es_w=es_w, vec_w=vec_w)]

def rrf_fuse_with_scores(es_hits, vec_hits, k=60, topk=10, es_w=1.0, vec_w=1.0):
    """Return ranked list of {id, score} using Reciprocal Rank Fusion."""
    scores={}
    def add(hits,w):
        for i,h in enumerate(hits, start=1):
            scores[h['id']] = scores.get(h['id'],0.0)+w*(1.0/(k+i))
    add(es_hits, es_w); add(vec_hits, vec_w)
    return [{"id": cid, "score": sc} for cid,sc in sorted(scores.items(), key=lambda x:x[1], reverse=True)[:topk]]
