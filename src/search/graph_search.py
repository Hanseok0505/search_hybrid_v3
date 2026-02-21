from __future__ import annotations

import os
import json
import hashlib
import time
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from neo4j import GraphDatabase

from src.common.config import env, env_bool
from src.search.code_extract import extract_codes
from src.common.metrics import GRAPH_CALLS, GRAPH_LAT

try:
    import redis  # type: ignore
except Exception:
    redis = None  # noqa


def _redis_client():
    if redis is None:
        return None
    try:
        return redis.from_url(env("REDIS_URL"))
    except Exception:
        return None


def _cache_key(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return "graph:" + hashlib.sha256(raw).hexdigest()


def _cache_get(obj: Any) -> Optional[dict]:
    if not env_bool("GRAPH_CACHE_ENABLED", "true"):
        return None
    r = _redis_client()
    if not r:
        return None
    try:
        v = r.get(_cache_key(obj))
        if not v:
            return None
        out = json.loads(v)
        return out if isinstance(out, dict) else None
    except Exception:
        return None


def _cache_set(obj: Any, value: dict) -> None:
    if not env_bool("GRAPH_CACHE_ENABLED", "true"):
        return
    r = _redis_client()
    if not r:
        return
    ttl = int(os.getenv("GRAPH_CACHE_TTL_SEC", "120"))
    try:
        r.setex(_cache_key(obj), ttl, json.dumps(value, ensure_ascii=False))
    except Exception:
        return


@lru_cache(maxsize=1)
def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))


def _safe_list(x: List[str]) -> List[str]:
    # Avoid huge ACL lists in cache key / params
    x = [str(a) for a in (x or []) if a]
    return x[: int(os.getenv("GRAPH_ACL_TERMS_MAX", "80"))]



def _acl_prefixes() -> dict:
    """ACL dimension prefixes (mirrors ES filter builder)."""
    return {
        "dept": (env("ACL_DEPT_PREFIX", "dept:") or "dept:").strip(),
        "site": (env("ACL_SITE_PREFIX", "site:") or "site:").strip(),
        "trade": (env("ACL_TRADE_PREFIX", "trade:") or "trade:").strip(),
        "vendor": (env("ACL_VENDOR_PREFIX", "vendor:") or "vendor:").strip(),
        "contract": (env("ACL_CONTRACT_PREFIX", "contract:") or "contract:").strip(),
    }


def _split_terms_by_prefix(terms: List[str], prefix: str) -> List[str]:
    prefix = (prefix or "").strip()
    if not prefix:
        return []
    return [t for t in (terms or []) if isinstance(t, str) and t.startswith(prefix)]


def _cy_acl_clause(alias: str, *, acl_bypass: bool, missing_public: bool) -> str:
    """Return a Cypher snippet enforcing the same ACL semantics as ES.

    - public_term overrides restrictions
    - base allow (intersection with $acl_all)
    - dimension gating for each prefix

    Required parameters:
      public_term, acl_all, acl_deny,
      p_dept,p_site,p_trade,p_vendor,p_contract,
      acl_dept,acl_site,acl_trade,acl_vendor,acl_contract
    """
    if acl_bypass:
        return ""

    deny_ok = f"none(a IN coalesce({alias}.acl,[]) WHERE a IN $acl_deny)"

    pub = f"any(a IN coalesce({alias}.acl,[]) WHERE a = $public_term)"
    base = f"any(a IN coalesce({alias}.acl,[]) WHERE a IN $acl_all)"

    dims = [
        f"(none(a IN coalesce({alias}.acl,[]) WHERE a STARTS WITH $p_dept) OR any(a IN coalesce({alias}.acl,[]) WHERE a IN $acl_dept))",
        f"(none(a IN coalesce({alias}.acl,[]) WHERE a STARTS WITH $p_site) OR any(a IN coalesce({alias}.acl,[]) WHERE a IN $acl_site))",
        f"(none(a IN coalesce({alias}.acl,[]) WHERE a STARTS WITH $p_trade) OR any(a IN coalesce({alias}.acl,[]) WHERE a IN $acl_trade))",
        f"(none(a IN coalesce({alias}.acl,[]) WHERE a STARTS WITH $p_vendor) OR any(a IN coalesce({alias}.acl,[]) WHERE a IN $acl_vendor))",
        f"(none(a IN coalesce({alias}.acl,[]) WHERE a STARTS WITH $p_contract) OR any(a IN coalesce({alias}.acl,[]) WHERE a IN $acl_contract))",
    ]
    dims_expr = " AND ".join(dims)

    miss = f"(size(coalesce({alias}.acl,[]))=0)"
    if missing_public:
        expr = f"({deny_ok} AND ({pub} OR (({base}) AND ({dims_expr})) OR {miss}))"
    else:
        expr = f"({deny_ok} AND ({pub} OR (({base}) AND ({dims_expr}))))"

    return "AND " + expr


def decide_graph(query: str, intent: str | None = None, *, explicit: Optional[bool] = None, mode: Optional[str] = None) -> Tuple[bool, str]:
    """Decide whether to use KG augmentation for this query.

    Strategy:
    - explicit True/False wins.
    - Otherwise, GRAPH_SEARCH_ENABLED & GRAPH_SEARCH_MODE.
    - auto mode triggers on advanced intents, relational keywords, or code-like tokens.
    """
    if explicit is not None:
        return bool(explicit), "explicit"

    if not env_bool("GRAPH_SEARCH_ENABLED", "true"):
        return False, "disabled"

    mode = (mode or os.getenv("GRAPH_SEARCH_MODE", "auto")).strip().lower()
    if mode in ("off", "false", "disabled"):
        return False, "off"
    if mode == "always":
        return True, "always"

    # auto
    ql = (query or "").lower()
    codes = extract_codes(query)
    relational = any(k in ql for k in ["관련", "연관", "영향", "파급", "추적", "계보", "dependency", "impact", "원인", "대책", "조치", "리스크", "이슈"])
    advanced_intent = intent in ("EXPLAIN_SUMMARY", "CODE_LOOKUP")
    long_q = len((query or "").strip()) >= int(os.getenv("GRAPH_AUTO_MIN_QUERY_CHARS", "14"))
    if codes or relational or advanced_intent or long_q:
        return True, "auto"
    return False, "auto_skip"


def expand_context(
    tenant_id: str,
    project_scope: str,
    seed_doc_ids: List[str],
    acl_terms: List[str],
    sec_levels: List[str],
    query: str,
    *,
    max_seeds: Optional[int] = None,
    max_related_docs: Optional[int] = None,
    min_shared_entities: Optional[int] = None,
    max_entities: Optional[int] = None,
    acl_bypass: bool = False,
) -> Dict[str, Any]:
    """Fetch a small graph context for advanced search/QA.

    Returns a dict with:
    - seed_docs: List[str]
    - codes: List[str]
    - code_docs: List[str] (docs connected to code entities)
    - related_docs: List[{"doc_id":..., "shared_cnt":..., "shared_entities":[...]}]
    - top_entities: List[{"label":..., "key":..., "freq":...}]
    - added_doc_ids: List[str] (union of code_docs + related docs doc_id)
    - note: str (decision/explanation)
    """
    seed_doc_ids = [str(x) for x in (seed_doc_ids or []) if x]
    codes = extract_codes(query)

    max_seeds = int(max_seeds or os.getenv("GRAPH_SEARCH_MAX_SEEDS", "10"))
    max_related_docs = int(max_related_docs or os.getenv("GRAPH_SEARCH_MAX_RELATED_DOCS", "25"))
    min_shared_entities = int(min_shared_entities or os.getenv("GRAPH_SEARCH_MIN_SHARED_ENTITIES", "1"))
    max_entities = int(max_entities or os.getenv("GRAPH_SEARCH_MAX_ENTITIES", "20"))

    seed_doc_ids = seed_doc_ids[:max_seeds]
    acl_terms = _safe_list(acl_terms)
    sec_levels = [str(x) for x in (sec_levels or []) if x]

    cache_obj = {
        "tid": tenant_id,
        "scope": project_scope,
        "seed": seed_doc_ids,
        "codes": codes[:8],
        "acl": sorted(acl_terms)[:40],
        "acl_bypass": bool(acl_bypass),
        "sec": sorted(sec_levels),
        "ms": max_seeds,
        "mrd": max_related_docs,
        "mse": min_shared_entities,
        "me": max_entities,
    }
    cached = _cache_get(cache_obj)
    if cached:
        cached["note"] = cached.get("note") or "cached"
        GRAPH_CALLS.labels(outcome="cache_hit").inc()
        return cached

    t0 = time.time()

    drv = _drv()

    # ACL params for ABAC-aware filtering (mirrors ES)
    prefixes = _acl_prefixes()
    public_term = (env("ACL_PUBLIC_TERM", "public") or "public").strip()
    missing_public = ((env("ACL_MISSING_POLICY", "deny") or "deny").strip().lower() == "public")

    deny_prefix = (env("ACL_DENY_PREFIX", "deny:") or "deny:").strip()
    allow_terms = _safe_list([t for t in (acl_terms or []) if t and not (deny_prefix and str(t).startswith(deny_prefix))])

    acl_all = allow_terms
    acl_dept = _split_terms_by_prefix(allow_terms, prefixes.get("dept", "dept:"))
    acl_site = _split_terms_by_prefix(allow_terms, prefixes.get("site", "site:"))
    acl_trade = _split_terms_by_prefix(allow_terms, prefixes.get("trade", "trade:"))
    acl_vendor = _split_terms_by_prefix(allow_terms, prefixes.get("vendor", "vendor:"))
    acl_contract = _split_terms_by_prefix(allow_terms, prefixes.get("contract", "contract:"))

    # Deny terms derived from caller claims (deny overrides allow)
    is_anonymous = (len(allow_terms) == 1 and allow_terms[0] == public_term) or (not allow_terms)
    acl_deny: List[str] = []
    if deny_prefix:
        for t in allow_terms:
            if t == public_term and not is_anonymous:
                continue
            acl_deny.append(f"{deny_prefix}{t}")
    acl_deny = _safe_list(acl_deny)

    acl_params = {
        "public_term": public_term,
        "acl_all": acl_all,
        "acl_deny": acl_deny,
        "p_dept": prefixes.get("dept", "dept:"),
        "p_site": prefixes.get("site", "site:"),
        "p_trade": prefixes.get("trade", "trade:"),
        "p_vendor": prefixes.get("vendor", "vendor:"),
        "p_contract": prefixes.get("contract", "contract:"),
        "acl_dept": acl_dept,
        "acl_site": acl_site,
        "acl_trade": acl_trade,
        "acl_vendor": acl_vendor,
        "acl_contract": acl_contract,
    }

    acl_d = _cy_acl_clause("d", acl_bypass=acl_bypass, missing_public=missing_public)
    acl_d2 = _cy_acl_clause("d2", acl_bypass=acl_bypass, missing_public=missing_public)

    # 1) docs directly matched by query codes (if any)
    code_docs: List[str] = []
    code_neighborhoods: List[Dict[str, Any]] = []
    if codes:
        q_codes = f"""
        UNWIND $codes AS code
        MATCH (d:Document {{tenant_id:$tid}})-[:RELATES_TO]->(e)
        WHERE d.security_level IN $sec
          {acl_d}
          AND coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.rfi_no,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id,e.key) = code
        RETURN DISTINCT d.doc_id AS doc_id
        LIMIT $limit
        """
        try:
            with drv.session() as s:
                rows = s.run(q_codes, tid=tenant_id, **acl_params, sec=sec_levels, codes=codes[:8], limit=max_related_docs)
                code_docs = [r["doc_id"] for r in rows]
        except Exception:
            code_docs = []

        # neighborhood per code (tiny, for QA usefulness)
        q_nb = f"""
        UNWIND $codes AS code
        MATCH (e)
        WHERE e.tenant_id=$tid
          AND coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.rfi_no,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id,e.key) = code
        WITH e, code
        MATCH (d:Document {{tenant_id:$tid}})-[:RELATES_TO]->(e)
        WHERE d.security_level IN $sec
          {acl_d}
        WITH code, collect(distinct d.doc_id)[0..$doc_limit] AS docs
        MATCH (d2:Document {{tenant_id:$tid}})-[:RELATES_TO]->(e2)
        WHERE d2.doc_id IN docs
        WITH code, docs, collect(distinct labels(e2)[0] + ":" + coalesce(e2.drawing_no,e2.co_no,e2.ncr_no,e2.rfi_id,e2.rfi_no,e2.activity_id,e2.vendor_id,e2.material_id,e2.elem_id,e2.rev_id,e2.key))[0..$ent_limit] AS entities
        RETURN code, docs, entities
        """
        try:
            with drv.session() as s:
                rows = s.run(
                    q_nb,
                    tid=tenant_id,
                    **acl_params,
                    sec=sec_levels,
                    codes=codes[:3],
                    doc_limit=8,
                    ent_limit=14,
                )
                for r in rows:
                    code_neighborhoods.append({"code": r["code"], "docs": r["docs"] or [], "entities": r["entities"] or []})
        except Exception:
            code_neighborhoods = []

    # 2) Top entities attached to seed docs
    top_entities: List[Dict[str, Any]] = []
    if seed_doc_ids:
        q_ent = f"""
        MATCH (d:Document {{tenant_id:$tid}})-[:RELATES_TO]->(e)
        WHERE d.doc_id IN $seed
          AND d.security_level IN $sec
          {acl_d}
        WITH labels(e)[0] AS label,
             coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.rfi_no,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id,e.key) AS key,
             count(distinct d) AS freq
        WHERE key IS NOT NULL AND key <> ''
        RETURN label, key, freq
        ORDER BY freq DESC
        LIMIT $limit
        """
        try:
            with drv.session() as s:
                rows = s.run(q_ent, tid=tenant_id, **acl_params, sec=sec_levels, seed=seed_doc_ids, limit=max_entities)
                for r in rows:
                    top_entities.append({"label": r["label"], "key": r["key"], "freq": int(r["freq"] or 0)})
        except Exception:
            top_entities = []

    # 3) Related docs via shared entities with seed docs (1-hop)
    related_docs: List[Dict[str, Any]] = []
    if seed_doc_ids:
        q_rel = f"""
        MATCH (d:Document {{tenant_id:$tid}})-[:RELATES_TO]->(e)<-[:RELATES_TO]-(d2:Document {{tenant_id:$tid}})
        WHERE d.doc_id IN $seed
          AND d2.security_level IN $sec
          {acl_d2}
          AND d2.doc_id <> d.doc_id
        WITH d2, count(distinct e) AS shared_cnt,
             collect(distinct labels(e)[0] + ":" + coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.rfi_no,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id,e.key))[0..3] AS shared_entities
        WHERE shared_cnt >= $min_shared
        RETURN d2.doc_id AS doc_id, shared_cnt, shared_entities
        ORDER BY shared_cnt DESC
        LIMIT $limit
        """
        try:
            with drv.session() as s:
                rows = s.run(
                    q_rel,
                    tid=tenant_id,
                    **acl_params,
                    sec=sec_levels,
                    seed=seed_doc_ids,
                    min_shared=min_shared_entities,
                    limit=max_related_docs,
                )
                for r in rows:
                    related_docs.append(
                        {
                            "doc_id": r["doc_id"],
                            "shared_cnt": int(r["shared_cnt"] or 0),
                            "shared_entities": r["shared_entities"] or [],
                        }
                    )
        except Exception:
            related_docs = []

    # 4) Example 2-hop paths (seed_doc -> entity -> related_doc) for "왜 관련?" explanations
    path_examples: List[Dict[str, Any]] = []
    if seed_doc_ids and related_docs:
        rel_ids = [str(x.get("doc_id") or "") for x in (related_docs or []) if x.get("doc_id")]
        rel_ids = rel_ids[: int(os.getenv("GRAPH_SEARCH_MAX_PATH_RELATED_DOCS", "10"))]
        q_paths = """
        UNWIND $related AS rd
        MATCH (d:Document {tenant_id:$tid})-[:RELATES_TO]->(e)<-[:RELATES_TO]-(d2:Document {tenant_id:$tid})
        WHERE d.doc_id IN $seed
          AND d2.doc_id = rd
          AND d2.security_level IN $sec
          AND any(a IN coalesce(d2.acl,[]) WHERE a IN $acl)
        WITH rd AS related_doc,
             d.doc_id AS seed_doc,
             labels(e)[0] AS label,
             coalesce(e.drawing_no,e.co_no,e.ncr_no,e.rfi_id,e.rfi_no,e.activity_id,e.vendor_id,e.material_id,e.elem_id,e.rev_id,e.key) AS key
        WHERE key IS NOT NULL AND key <> ''
        WITH related_doc,
             collect(distinct {seed_doc: seed_doc, entity: label + ":" + key})[0..$limit] AS examples
        RETURN related_doc AS doc_id, examples
        """
        try:
            with drv.session() as s:
                rows = s.run(
                    q_paths,
                    tid=tenant_id,
                    **acl_params,
                    sec=sec_levels,
                    seed=seed_doc_ids,
                    related=rel_ids,
                    limit=int(os.getenv("GRAPH_SEARCH_MAX_PATHS_PER_RELATED", "4")),
                )
                for r in rows:
                    path_examples.append({"doc_id": r["doc_id"], "examples": r["examples"] or []})
        except Exception:
            path_examples = []

    added_doc_ids: List[str] = []
    seen = set()
    for d in (code_docs or []):
        if d and d not in seen:
            seen.add(d)
            added_doc_ids.append(d)
    for x in related_docs:
        d = x.get("doc_id")
        if d and d not in seen:
            seen.add(d)
            added_doc_ids.append(d)

    out = {
        "seed_docs": seed_doc_ids,
        "codes": codes[:8],
        "code_docs": code_docs[:max_related_docs],
        "code_neighborhoods": code_neighborhoods,
        "related_docs": related_docs,
        "path_examples": path_examples,
        "top_entities": top_entities,
        "added_doc_ids": added_doc_ids[: (max_related_docs + 10)],
        "note": "live",
    }
    _cache_set(cache_obj, out)
    GRAPH_CALLS.labels(outcome="live_ok").inc()
    GRAPH_LAT.labels(outcome="live_ok").observe(time.time() - t0)
    return out
