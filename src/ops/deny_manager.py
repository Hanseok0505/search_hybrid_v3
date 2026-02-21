from __future__ import annotations

"""Admin utilities for managing deny terms in document ACL.

Design
------
- Store deny rules inside the existing `acl: keyword[]` field.
- A deny term is encoded as:  <ACL_DENY_PREFIX><allow_term>
  e.g. deny:user:U123, deny:dept:SAFETY

Why
---
Operationally, you will need fast incident response (e.g., sensitive doc should be hidden
from a specific user/role/department). This utility updates ES doc & chunk indexes and
(optionally) the Neo4j Document node's acl property.

Constraints
-----------
- No schema change
- No SQLite
- Keep updates bounded (single doc_id at a time)
"""

from typing import Any, Dict, List, Optional

from src.common.config import env, env_bool

from src.indexers.es_setup import es_client

try:
    from neo4j import GraphDatabase  # type: ignore
except Exception:
    GraphDatabase = None


def _uniq_keep(xs: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for x in xs or []:
        s = str(x or "").strip()
        if not s:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def deny_prefix() -> str:
    return (env("ACL_DENY_PREFIX", "deny:") or "deny:").strip() or "deny:"


def normalize_deny_terms(terms: List[str]) -> List[str]:
    dp = deny_prefix()
    out: List[str] = []
    for t in terms or []:
        s = str(t or "").strip()
        if not s:
            continue
        if s.startswith(dp):
            out.append(s)
        else:
            out.append(f"{dp}{s}")
    return _uniq_keep(out)[: int(env("ACL_DENY_TERMS_MAX", "200"))]


def _fetch_doc_acl(es, *, tenant_id: str, doc_id: str) -> Optional[List[str]]:
    idx = env("ES_DOC_INDEX")
    try:
        r = es.search(
            index=idx,
            size=1,
            query={"bool": {"filter": [{"term": {"tenant_id": tenant_id}}, {"term": {"doc_id": doc_id}}]}},
            _source=["acl"],
        )
        hits = (r.get("hits") or {}).get("hits") or []
        if not hits:
            return None
        src = hits[0].get("_source") or {}
        acl = src.get("acl") or []
        if isinstance(acl, list):
            return [str(x) for x in acl if str(x).strip()]
        return []
    except Exception:
        return None


def _update_acl_by_query(es, *, index: str, tenant_id: str, doc_id: str, script_source: str, params: dict) -> Dict[str, Any]:
    refresh = env_bool("ES_REFRESH_ON_WRITE", "false")
    try:
        r = es.update_by_query(
            index=index,
            query={"bool": {"filter": [{"term": {"tenant_id": tenant_id}}, {"term": {"doc_id": doc_id}}]}},
            script={"source": script_source, "lang": "painless", "params": params},
            conflicts="proceed",
            refresh=refresh,
        )
        return r or {}
    except Exception as e:
        return {"error": str(e)}


def add_deny(
    *,
    tenant_id: str,
    doc_id: str,
    deny_terms: List[str],
    propagate_chunks: bool = True,
    update_graph: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    es = es_client()
    idx_doc = env("ES_DOC_INDEX")
    idx_chunk = env("ES_CHUNK_INDEX")

    terms = normalize_deny_terms(deny_terms)
    if not terms:
        return {"ok": False, "reason": "no_terms"}

    before = _fetch_doc_acl(es, tenant_id=tenant_id, doc_id=doc_id)
    if before is None:
        return {"ok": False, "reason": "doc_not_found"}

    # compute after (for dry_run)
    after_set = set(before or [])
    for t in terms:
        after_set.add(t)
    after = _uniq_keep(list(after_set))

    if dry_run:
        return {"ok": True, "dry_run": True, "doc_id": doc_id, "before": before, "after": after, "terms": terms}

    script_add = (
        "if (ctx._source.acl == null) { ctx._source.acl = new ArrayList(); } "
        "for (t in params.terms) { if (!ctx._source.acl.contains(t)) { ctx._source.acl.add(t); } }"
    )

    res_doc = _update_acl_by_query(es, index=idx_doc, tenant_id=tenant_id, doc_id=doc_id, script_source=script_add, params={"terms": terms})
    res_chunk = None
    if propagate_chunks:
        res_chunk = _update_acl_by_query(es, index=idx_chunk, tenant_id=tenant_id, doc_id=doc_id, script_source=script_add, params={"terms": terms})

    # fetch updated
    updated = _fetch_doc_acl(es, tenant_id=tenant_id, doc_id=doc_id) or after

    graph_res = None
    if update_graph:
        graph_res = _update_graph_acl(tenant_id=tenant_id, doc_id=doc_id, acl=updated)

    return {
        "ok": True,
        "doc_id": doc_id,
        "terms": terms,
        "updated_acl": updated,
        "es": {"doc": res_doc, "chunk": res_chunk},
        "graph": graph_res,
    }


def remove_deny(
    *,
    tenant_id: str,
    doc_id: str,
    deny_terms: List[str],
    propagate_chunks: bool = True,
    update_graph: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    es = es_client()
    idx_doc = env("ES_DOC_INDEX")
    idx_chunk = env("ES_CHUNK_INDEX")

    terms = normalize_deny_terms(deny_terms)
    if not terms:
        return {"ok": False, "reason": "no_terms"}

    before = _fetch_doc_acl(es, tenant_id=tenant_id, doc_id=doc_id)
    if before is None:
        return {"ok": False, "reason": "doc_not_found"}

    after = [x for x in (before or []) if x not in set(terms)]

    if dry_run:
        return {"ok": True, "dry_run": True, "doc_id": doc_id, "before": before, "after": after, "terms": terms}

    script_remove = (
        "if (ctx._source.acl != null) { "
        "def out = new ArrayList(); "
        "for (x in ctx._source.acl) { if (!params.terms.contains(x)) { out.add(x); } } "
        "ctx._source.acl = out; }"
    )

    res_doc = _update_acl_by_query(es, index=idx_doc, tenant_id=tenant_id, doc_id=doc_id, script_source=script_remove, params={"terms": terms})
    res_chunk = None
    if propagate_chunks:
        res_chunk = _update_acl_by_query(es, index=idx_chunk, tenant_id=tenant_id, doc_id=doc_id, script_source=script_remove, params={"terms": terms})

    updated = _fetch_doc_acl(es, tenant_id=tenant_id, doc_id=doc_id) or after

    graph_res = None
    if update_graph:
        graph_res = _update_graph_acl(tenant_id=tenant_id, doc_id=doc_id, acl=updated)

    return {
        "ok": True,
        "doc_id": doc_id,
        "terms": terms,
        "updated_acl": updated,
        "es": {"doc": res_doc, "chunk": res_chunk},
        "graph": graph_res,
    }


def list_deny(*, tenant_id: str, doc_id: str) -> Dict[str, Any]:
    es = es_client()
    before = _fetch_doc_acl(es, tenant_id=tenant_id, doc_id=doc_id)
    if before is None:
        return {"ok": False, "reason": "doc_not_found"}
    dp = deny_prefix()
    deny_terms = [x for x in (before or []) if dp and str(x).startswith(dp)]
    return {"ok": True, "doc_id": doc_id, "deny_terms": deny_terms, "acl": before}


def _update_graph_acl(*, tenant_id: str, doc_id: str, acl: List[str]) -> Dict[str, Any] | None:
    if GraphDatabase is None:
        return {"ok": False, "reason": "neo4j_not_installed"}
    uri = env("NEO4J_URI", "")
    if not uri:
        return {"ok": False, "reason": "neo4j_not_configured"}
    try:
        drv = GraphDatabase.driver(uri, auth=(env("NEO4J_USER"), env("NEO4J_PASS")))
        with drv.session() as s:
            s.run(
                "MATCH (d:Document {tenant_id:$tid, doc_id:$doc}) SET d.acl=$acl RETURN d.doc_id as doc_id",
                tid=tenant_id,
                doc=doc_id,
                acl=list(acl or []),
            )
        drv.close()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}
