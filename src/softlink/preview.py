from neo4j import GraphDatabase
from elasticsearch import Elasticsearch
from src.common.config import env
from src.security.snippet_policy import snippet_by_security
from src.security.masking import mask_text

def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

def _es():
    return Elasticsearch(env("ES_URL"), basic_auth=(env("ES_USER"), env("ES_PASS")), request_timeout=60)

def fetch_evidence(tenant_id: str, project_id: str, doc_id: str, entity_label: str, entity_key: str):
    q = f"""
    MATCH (d:Document {{tenant_id:$tid, project_id:$pid, doc_id:$doc}})-[r:SUGGESTS_LINK]->(e:{entity_label} {{tenant_id:$tid}})
    WHERE r.key = $ekey
    RETURN r.evidence_start as s,
           r.evidence_end as e,
           r.evidence_span as span,
           r.evidence_spans as spans,
           r.evidence_starts as starts,
           r.evidence_ends as ends,
           r.confidence as confidence
    """
    drv = _drv()
    with drv.session() as s:
        row = s.run(q, tid=tenant_id, pid=project_id, doc=doc_id, ekey=entity_key).single()
    drv.close()
    return dict(row) if row else None

def fetch_doc_body(project_id: str, doc_id: str):
    es = _es()
    r = es.get(index=env("ES_DOC_INDEX"), id=doc_id, routing=project_id, ignore=[404])
    if not r or not r.get("found"):
        return None
    src = r["_source"]
    return {
        "body": src.get("body", "") or "",
        "security_level": src.get("security_level", "low"),
        "title": src.get("title", "") or ""
    }

def _build_snippet(body: str, lvl: str, s: int | None, e: int | None, span: str, window: int):
    if s is None or e is None:
        sn = snippet_by_security(span or "", lvl)
        sn = mask_text(sn)
        return {
            "snippet": sn,
            "highlight_start": 0 if sn else None,
            "highlight_end": len(sn) if sn else None,
            "evidence_start": None,
            "evidence_end": None,
            "evidence_span": span
        }

    s = max(0, int(s))
    e = min(len(body), int(e))
    a = max(0, s - window)
    b = min(len(body), e + window)
    snippet = body[a:b]
    snippet = snippet_by_security(snippet, lvl)
    snippet = mask_text(snippet)
    hs = max(0, s - a)
    he = min(len(snippet), e - a)
    return {
        "snippet": snippet,
        "highlight_start": hs,
        "highlight_end": he,
        "evidence_start": s,
        "evidence_end": e,
        "evidence_span": span
    }

def preview_snippet(tenant_id: str, project_id: str, doc_id: str, entity_label: str, entity_key: str, window: int = 240):
    ev = fetch_evidence(tenant_id, project_id, doc_id, entity_label, entity_key)
    d = fetch_doc_body(project_id, doc_id)
    if not ev or not d:
        return None

    body = d["body"]
    lvl = d["security_level"]

    if lvl == "critical":
        return {
            "doc_id": doc_id,
            "title": d["title"],
            "security_level": lvl,
            "snippet": "[REDACTED: CRITICAL CONTENT]",
            "highlight_start": None,
            "highlight_end": None,
            "confidence": ev.get("confidence"),
            "evidence_span": ev.get("span"),
            "evidences": []
        }

    spans = ev.get("spans") or ([] if not ev.get("span") else [ev.get("span")])
    starts = ev.get("starts") or ([] if ev.get("s") is None else [ev.get("s")])
    ends = ev.get("ends") or ([] if ev.get("e") is None else [ev.get("e")])

    evidences = []
    for i, sp in enumerate(spans[:3]):
        s = starts[i] if i < len(starts) else None
        e = ends[i] if i < len(ends) else None
        evidences.append(_build_snippet(body, lvl, s, e, sp, window))

    primary = evidences[0] if evidences else _build_snippet(body, lvl, ev.get("s"), ev.get("e"), ev.get("span") or "", window)

    return {
        "doc_id": doc_id,
        "title": d["title"],
        "security_level": lvl,
        "snippet": primary["snippet"],
        "highlight_start": primary["highlight_start"],
        "highlight_end": primary["highlight_end"],
        "confidence": ev.get("confidence"),
        "evidence_span": primary.get("evidence_span"),
        "evidences": evidences
    }
