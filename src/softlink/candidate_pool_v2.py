from src.softlink.candidate_pool import fetch_candidate_entities
from src.common.config import env
from elasticsearch import Elasticsearch
from pymilvus import connections, Collection
from src.common.embedder import Embedder

def _es():
    return Elasticsearch(env("ES_URL"), basic_auth=(env("ES_USER"), env("ES_PASS")), request_timeout=60)

def es_entity_search(query: str, tenant_id: str, project_id: str, acl_terms: list[str], sec_levels: list[str], topn=80):
    idx = env("ES_ENTITY_INDEX","")
    if not idx:
        return []
    r = _es().search(
        index=idx,
        routing=project_id,
        size=topn,
        query={
            "bool":{
                "must":[{"multi_match":{"query":query,"fields":["name^3","aliases^2","desc"]}}],
                "filter":[
                    {"term":{"tenant_id":tenant_id}},
                    {"term":{"project_id":project_id}},
                    {"terms":{"security_level":sec_levels}},
                    {"terms":{"acl":acl_terms}}
                ]
            }
        },
        _source=["entity_label","key","name","desc"]
    )
    out=[]
    for h in r["hits"]["hits"]:
        s=h["_source"]
        out.append({"label":s["entity_label"],"key":s["key"],"desc":(s.get("desc") or s.get("name") or "")})
    return out

def milvus_entity_search(query: str, tenant_id: str, project_id: str, topn=60):
    col_name = env("MILVUS_ENTITY_COLLECTION","")
    if not col_name:
        return []
    connections.connect(host=env("MILVUS_HOST"), port=env("MILVUS_PORT"))
    col = Collection(col_name)
    col.load()
    emb = Embedder()
    qv = emb.embed([query])[0].tolist()
    expr = f'tenant_id == "{tenant_id}" and project_id == "{project_id}"'
    res = col.search([qv], "embedding", {"metric_type":"IP","params":{"ef":128}}, limit=topn, expr=expr,
                     output_fields=["entity_label","entity_key","text"])
    out=[]
    for h in res[0]:
        out.append({"label":h.entity.get("entity_label"),"key":h.entity.get("entity_key"),"desc":h.entity.get("text","")})
    return out

def build_candidates(query: str, doc: dict, tenant_id: str, project_id: str, acl_terms: list[str], sec_levels: list[str], limit: int = 150):
    neo = fetch_candidate_entities(tenant_id, project_id, acl_terms, sec_levels, limit=300)
    es_c = es_entity_search(query, tenant_id, project_id, acl_terms, sec_levels, topn=80)
    mv_c = milvus_entity_search(query, tenant_id, project_id, topn=60)

    merged = {}
    def add(lst, bonus):
        for x in lst:
            k = f"{x['label']}::{x['key']}"
            if k not in merged:
                merged[k] = {**x, "score": 0.0}
            merged[k]["score"] += bonus

    add(neo, 2.0)
    add(es_c, 1.5)
    add(mv_c, 1.2)

    refs = doc.get("refs", {})
    sig_keys = set(refs.values()) if isinstance(refs, dict) else set()
    for v in merged.values():
        if v["key"] in sig_keys:
            v["score"] += 2.5

    out = sorted(merged.values(), key=lambda x: x["score"], reverse=True)[:limit]
    return [{"label":x["label"],"key":x["key"],"desc":x.get("desc","")} for x in out]
