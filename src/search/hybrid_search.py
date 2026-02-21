from __future__ import annotations

import os
import re
from elasticsearch import Elasticsearch
from pymilvus import connections, Collection

from src.common.config import env, env_bool
from src.common.redis_cache import cache
from src.common.rrf import rrf_fuse_with_scores
from src.security.snippet_policy import snippet_by_security
from src.indexers.milvus_setup import partition_name
from src.search.graph_expand import approved_softlinks_for_docs
from src.search.graph_search import decide_graph, expand_context
from src.search.rerank import rerank as rerank_apply
from src.search.code_extract import extract_codes
from src.search.ranking_profile import select_profile
from src.common.project_scope import scope_key, primary_project_id
from src.search.intent_boost import abac_boost as abac_boost_for_intent


def es():
    return Elasticsearch(env("ES_URL"), basic_auth=(env("ES_USER"), env("ES_PASS")), request_timeout=60)


def milvus():
    connections.connect(host=env("MILVUS_HOST"), port=env("MILVUS_PORT"))
    return Collection(env("MILVUS_COLLECTION"))


def _uniq_keep(xs: list[str]) -> list[str]:
    out = []
    seen = set()
    for x in xs or []:
        if not x:
            continue
        if x in seen:
            continue
        seen.add(x)
        out.append(x)
    return out


def _project_clause(project_ids: list[str] | None, *, include_unassigned: bool = False):
    """Build an ES clause that matches docs in project scope.

    Supports:
    - legacy single project_id field
    - multi-valued project_ids field
    - optionally include unassigned docs (no project fields)
    """
    pids = _uniq_keep([str(x).strip() for x in (project_ids or []) if str(x).strip()])
    if not pids:
        return None
    should = [
        {"terms": {"project_id": pids}},
        {"terms": {"project_ids": pids}},
    ]
    if include_unassigned:
        # Support tenant-level documents that have no explicit project scope.
        # We represent them using DEFAULT_PROJECT_ID at ingest time.
        default_pid = env("DEFAULT_PROJECT_ID", "GLOBAL")
        if default_pid:
            should.append({"term": {"project_id": default_pid}})
            should.append({"term": {"project_ids": default_pid}})
        should.append({"bool": {"must_not": [{"exists": {"field": "project_id"}}, {"exists": {"field": "project_ids"}}]}})
    return {"bool": {"should": should, "minimum_should_match": 1}}


def _routing(project_ids: list[str] | None, *, include_unassigned: bool = False) -> str | None:
    if not env_bool("ES_SEARCH_USE_ROUTING", "false"):
        return None
    if include_unassigned:
        return None
    pids = _uniq_keep([str(x).strip() for x in (project_ids or []) if str(x).strip()])
    return pids[0] if len(pids) == 1 else None


def _acl_filter_clause(acl_terms: list[str], *, bypass: bool = False) -> dict | None:
    """Build an ES clause for ACL filtering (department ACL + light ABAC).

    Goals
    - Keep the system light: everything is encoded into a single keyword array field `acl`.
    - Enforce *dimension-aware* constraints without scripts:
        *Within* a dimension (e.g., site), OR semantics.
        *Across* dimensions (dept AND site AND vendor ...), AND semantics.

    Semantics
    - If bypass: return None (no ACL filtering).
    - If doc has ACL_PUBLIC_TERM => always visible.
    - Otherwise:
        - base allow: doc.acl intersects caller acl_terms
        - for each dimension prefix P (dept/site/trade/vendor/contract):
            - if the doc has any term starting with P, require match with caller terms for that prefix
            - if the doc has no such term, allow (dimension not restricted)
    - Missing/empty ACL policy via ACL_MISSING_POLICY:
        - deny (default): missing ACL docs are not visible
        - public: treat missing ACL as public
    """
    if bypass:
        return None

    terms = _uniq_keep([str(x).strip() for x in (acl_terms or []) if str(x).strip()])

    missing_policy = (env("ACL_MISSING_POLICY", "deny") or "deny").strip().lower()
    public_term = (env("ACL_PUBLIC_TERM", "public") or "public").strip()

    # Deny semantics (optional but recommended):
    # - Documents may include terms like deny:user:U123, deny:dept:SAFETY
    # - Deny overrides allow, even for public docs.
    deny_prefix = (env("ACL_DENY_PREFIX", "deny:") or "deny:").strip()

    # Split allow vs deny terms from caller (defensive)
    allow_terms = [t for t in terms if not (deny_prefix and t.startswith(deny_prefix))]

    # Compute deny terms that apply to the caller.
    # - For authenticated users, we exclude public_term to avoid accidental denial.
    # - For anonymous users (only public), include deny:public.
    is_anonymous = (len(allow_terms) == 1 and allow_terms[0] == public_term) or (not allow_terms)
    deny_terms: list[str] = []
    if deny_prefix:
        for t in allow_terms:
            if not t:
                continue
            if t == public_term and not is_anonymous:
                continue
            deny_terms.append(f"{deny_prefix}{t}")
    deny_clause = {"terms": {"acl": _uniq_keep(deny_terms)[: int(os.getenv("ACL_DENY_TERMS_MAX", "200"))]}} if deny_terms else None

    # base allow clause
    if not allow_terms:
        base_allow = {"term": {"acl": "__no_acl_terms__"}}
    else:
        base_allow = {"terms": {"acl": allow_terms}}

    prefixes = [
        (env("ACL_DEPT_PREFIX", "dept:") or "dept:").strip(),
        (env("ACL_SITE_PREFIX", "site:") or "site:").strip(),
        (env("ACL_TRADE_PREFIX", "trade:") or "trade:").strip(),
        (env("ACL_VENDOR_PREFIX", "vendor:") or "vendor:").strip(),
        (env("ACL_CONTRACT_PREFIX", "contract:") or "contract:").strip(),
    ]

    dim_clauses: list[dict] = []
    for p in [x for x in prefixes if x]:
        user_dim_terms = [t for t in allow_terms if t.startswith(p)]
        if user_dim_terms:
            dim_clauses.append(
                {
                    "bool": {
                        "should": [
                            {"terms": {"acl": user_dim_terms}},
                            {"bool": {"must_not": [{"prefix": {"acl": p}}]}},
                        ],
                        "minimum_should_match": 1,
                    }
                }
            )
        else:
            # caller has no attribute for this dimension => can only see docs that don't restrict it
            dim_clauses.append({"bool": {"must_not": [{"prefix": {"acl": p}}]}})

    non_public_clause = {"bool": {"must": [base_allow, *dim_clauses]}}

    should: list[dict] = []

    # Public docs always visible.
    if public_term:
        should.append({"term": {"acl": public_term}})

    # Non-public docs must satisfy base allow + dimension gating.
    should.append(non_public_clause)

    # Missing ACL policy.
    if missing_policy == "public":
        should.append({"bool": {"must_not": {"exists": {"field": "acl"}}}})

    out = {"bool": {"should": should, "minimum_should_match": 1}}
    if deny_clause:
        out["bool"].setdefault("must_not", [])
        out["bool"]["must_not"].append(deny_clause)
    return out


def _norm_section(sec: str) -> str:
    s = (sec or "").strip()
    if not s:
        return "_"
    # Normalize by first token-ish chunk
    s = s.replace(":", " ").replace("/", " ").replace("|", " ")
    return (s.split()[0] if s.split() else s)[:24].lower()


def _diversify_sections(items: list[dict], max_per_section: int) -> list[dict]:
    if max_per_section <= 0:
        return items
    out = []
    cnt: dict[str, int] = {}
    for it in items:
        sec = _norm_section(str(it.get("section") or ""))
        cnt.setdefault(sec, 0)
        if cnt[sec] >= max_per_section:
            continue
        cnt[sec] += 1
        out.append(it)
    


    return out
def _time_window_filter(days: int) -> dict:
    """ES date-math filter for created_at/updated_at within the last N days."""
    d = max(1, int(days))
    gte = f"now-{d}d/d"
    return {
        "bool": {
            "should": [
                {"range": {"updated_at": {"gte": gte}}},
                {"range": {"created_at": {"gte": gte}}},
            ],
            "minimum_should_match": 1,
        }
    }


def _fragment_for_rerank(text: str, query: str, *, max_chars: int = 280) -> str:
    """Best-effort small fragment around query codes/terms (no extra ES highlight).

    This is used only for LLM rerank inputs (internal), so keep it short.
    """
    t = (text or "").strip()
    if not t:
        return ""
    max_chars = max(80, int(max_chars))

    # 1) Prefer exact code matches (CO/NCR/RFI/DWG/ACT etc.)
    codes = extract_codes(query or "")
    for c in codes:
        if not c:
            continue
        idx = t.find(c)
        if idx >= 0:
            start = max(0, idx - 90)
            end = min(len(t), start + max_chars)
            return t[start:end].strip()

    # 2) Prefer longer alnum/ko tokens from query
    toks = re.findall(r"[0-9A-Za-z가-힣]{2,}", (query or ""))
    toks = _uniq_keep([x for x in toks if x and len(x) >= 2])[:8]
    tlow = t.lower()
    for tok in toks:
        idx = tlow.find(tok.lower())
        if idx >= 0:
            start = max(0, idx - 90)
            end = min(len(t), start + max_chars)
            return t[start:end].strip()

    return t[:max_chars].strip()




def _doc_fields_for_intent(intent: str | None) -> list[str]:
    """Return ES fields with boosts for doc-level candidate search.

    Keep this lightweight and conservative: doc index is only for coarse filtering.
    """
    it = (intent or "").upper()
    if it == "CODE_LOOKUP":
        return [
            "refs.drawing_no^12",
            "refs.co_no^12",
            "refs.ncr_no^12",
            "refs.rfi_no^12",
            "refs.activity_id^10",
            "title^5",
            "summary^3",
            "tags^2",
            "taxonomy^2",
            "body^1",
        ]
    if it == "EXPLAIN_SUMMARY":
        return [
            "summary^5",
            "title^4",
            "tags^3",
            "taxonomy^2",
            "body^2",
            "refs.drawing_no^6",
            "refs.co_no^6",
            "refs.ncr_no^6",
            "refs.rfi_no^6",
        ]
    if it == "RELATION_IMPACT":
        return [
            "title^4",
            "summary^4",
            "taxonomy^3",
            "tags^3",
            "body^2",
            "refs.drawing_no^8",
            "refs.co_no^8",
            "refs.ncr_no^8",
            "refs.rfi_no^8",
            "refs.activity_id^6",
        ]
    if it == "FACT_LOOKUP":
        return [
            "title^4",
            "body^3",
            "summary^2",
            "tags^2",
            "taxonomy^1",
        ]
    # GENERAL_SEARCH
    return [
        "title^4",
        "summary^3",
        "tags^3",
        "taxonomy^2",
        "body^2",
        "refs.drawing_no^8",
        "refs.co_no^8",
        "refs.ncr_no^8",
        "refs.rfi_no^8",
        "refs.activity_id^6",
    ]


def doc_candidates(
    query,
    tenant_id,
    project_ids: list[str] | None,
    acl_terms,
    sec_levels,
    topn=60,
    time_window_days: int | None = None,
    *,
    intent: str | None = None,
    preferred_doc_types: list[str] | None = None,
    preferred_taxonomies: list[str] | None = None,
    acl_boost_terms: list[str] | None = None,
    include_unassigned: bool = False,
    profile: dict | None = None,
    acl_bypass: bool = False,
):
    codes = extract_codes(query)

    should = [
        {
            "multi_match": {
                "query": query,
                "fields": _doc_fields_for_intent(intent),
            }
        }
    ]

    # Exact code boost (keyword terms) – only when codes are present
    for c in codes:
        cc = c.upper()
        if cc.startswith("CO"):
            should.append({"term": {"refs.co_no": {"value": cc, "boost": 30}}})
        elif cc.startswith("NCR"):
            should.append({"term": {"refs.ncr_no": {"value": cc, "boost": 30}}})
        elif cc.startswith("RFI"):
            should.append({"term": {"refs.rfi_no": {"value": cc, "boost": 30}}})
        elif cc.startswith("ACT"):
            should.append({"term": {"refs.activity_id": {"value": cc, "boost": 24}}})
        elif cc.startswith("DWG"):
            should.append({"term": {"refs.drawing_no": {"value": cc, "boost": 24}}})

    # Signals is nested – search via nested query (code-only to keep it lightweight)
    if codes:
        should.append(
            {
                "nested": {
                    "path": "signals",
                    "query": {"terms": {"signals.value": codes}},
                    "score_mode": "max",
                    "boost": 15,
                }
            }
        )

    
    # DocType/Taxonomy hints (boost only; no hard filtering)
    dt_boost = float((profile or {}).get("doc_type_boost_doc") or os.getenv("DOC_TYPE_BOOST", "6"))
    tx_boost = float((profile or {}).get("taxonomy_boost_doc") or os.getenv("TAXONOMY_BOOST", "4"))
    for dt in _uniq_keep([str(x or "").strip().lower() for x in (preferred_doc_types or []) if str(x or "").strip()])[:5]:
        should.append({"term": {"doc_type": {"value": dt, "boost": dt_boost}}})
    for tx in _uniq_keep([str(x or "").strip().lower() for x in (preferred_taxonomies or []) if str(x or "").strip()])[:5]:
        should.append({"term": {"taxonomy": {"value": tx, "boost": tx_boost}}})

    # ABAC context boosting (dept/site/trade implied by the query)
    acl_boost_terms = _uniq_keep([str(x) for x in (acl_boost_terms or []) if str(x).strip()])[:20]
    if acl_boost_terms:
        base_abac = float((profile or {}).get("abac_acl_boost_doc") or os.getenv("ABAC_ACL_BOOST_DOC", "4"))
        abac_boost = abac_boost_for_intent(
            intent,
            kind="doc",
            base=base_abac,
            project_id=primary_project_id(project_ids),
        )
        should.append({"constant_score": {"filter": {"terms": {"acl": acl_boost_terms}}, "boost": float(abac_boost)}})

    filters = [
        {"term": {"tenant_id": tenant_id}},
        {"terms": {"security_level": sec_levels}},
        *([_time_window_filter(time_window_days)] if (env_bool("TIME_WINDOW_FILTER_ENABLED", "true") and time_window_days) else []),
    ]
    acl_clause = _acl_filter_clause(list(acl_terms or []), bypass=bool(acl_bypass))
    if acl_clause:
        filters.append(acl_clause)
    p_clause = _project_clause(project_ids, include_unassigned=include_unassigned)
    if p_clause:
        filters.append(p_clause)

    r = es().search(
        index=env("ES_DOC_INDEX"),
        routing=_routing(project_ids, include_unassigned=include_unassigned),
        size=topn,
        query={
            "bool": {
                "should": should,
                "minimum_should_match": 1,
                "filter": filters,
            }
        },
        _source=["doc_id", "doc_type", "taxonomy", "title", "summary", "tags", "security_level", "acl", "refs", "signals"],
    )
    doc_ids = []
    meta = {}
    for h in r["hits"]["hits"]:
        s = h["_source"]
        doc_ids.append(s["doc_id"])
        meta[s["doc_id"]] = s
    return doc_ids, meta


def fetch_doc_meta_by_ids(
    tenant_id,
    project_ids: list[str] | None,
    acl_terms,
    sec_levels,
    doc_ids: list[str],
    time_window_days: int | None = None,
    *,
    include_unassigned: bool = False,
    acl_bypass: bool = False,
) -> dict:
    doc_ids = [str(x) for x in (doc_ids or []) if x]
    if not doc_ids:
        return {}
    # guard upper bound
    doc_ids = doc_ids[: int(os.getenv("GRAPH_DOC_META_FETCH_MAX", "120"))]
    filters = [
        {"term": {"tenant_id": tenant_id}},
        {"terms": {"doc_id": doc_ids}},
        {"terms": {"security_level": sec_levels}},
        *([_time_window_filter(time_window_days)] if (env_bool("TIME_WINDOW_FILTER_ENABLED", "true") and time_window_days) else []),
    ]
    acl_clause = _acl_filter_clause(list(acl_terms or []), bypass=bool(acl_bypass))
    if acl_clause:
        filters.append(acl_clause)
    p_clause = _project_clause(project_ids, include_unassigned=include_unassigned)
    if p_clause:
        filters.append(p_clause)

    r = es().search(
        index=env("ES_DOC_INDEX"),
        routing=_routing(project_ids, include_unassigned=include_unassigned),
        size=len(doc_ids),
        query={"bool": {"filter": filters}},
        _source=["doc_id", "doc_type", "taxonomy", "title", "summary", "tags", "security_level", "acl", "refs", "signals"],
    )
    meta = {}
    for h in r["hits"]["hits"]:
        s = h["_source"]
        meta[s["doc_id"]] = s
    return meta


def _chunk_fields_for_intent(intent: str | None) -> list[str]:
    it = (intent or "").upper()
    if it == "CODE_LOOKUP":
        return ["title^3", "section^3", "chunk_text^1"]
    if it == "EXPLAIN_SUMMARY":
        return ["title^3", "section^3", "chunk_text^2"]
    if it == "RELATION_IMPACT":
        return ["title^3", "section^2", "chunk_text^2"]
    if it == "FACT_LOOKUP":
        return ["title^2", "section^1", "chunk_text^3"]
    return ["title^3", "section^2", "chunk_text^2"]


def chunk_search(
    query,
    tenant_id,
    project_ids: list[str] | None,
    acl_terms,
    sec_levels,
    doc_ids,
    topn=80,
    highlight: bool = False,
    time_window_days: int | None = None,
    *,
    intent: str | None = None,
    kg_terms: list[str] | None = None,
    preferred_doc_types: list[str] | None = None,
    acl_boost_terms: list[str] | None = None,
    include_unassigned: bool = False,
    profile: dict | None = None,
    acl_bypass: bool = False,
):
    codes = extract_codes(query)

    filters = [
        {"term": {"tenant_id": tenant_id}},
        {"terms": {"security_level": sec_levels}},
    ]
    acl_clause = _acl_filter_clause(list(acl_terms or []), bypass=bool(acl_bypass))
    if acl_clause:
        filters.append(acl_clause)
    p_clause = _project_clause(project_ids, include_unassigned=include_unassigned)
    if p_clause:
        filters.append(p_clause)
    if env_bool("TIME_WINDOW_FILTER_ENABLED", "true") and time_window_days:
        filters.append(_time_window_filter(time_window_days))
    if doc_ids:
        filters.append({"terms": {"doc_id": doc_ids}})

    must = [{"multi_match": {"query": query, "fields": _chunk_fields_for_intent(intent)}}]
    should = [
        {"match_phrase": {"section": {"query": "지연", "boost": 3}}},
        {"match_phrase": {"section": {"query": "대책", "boost": 3}}},
        {"match_phrase": {"section": {"query": "원인", "boost": 2}}},
        {"match_phrase": {"section": {"query": "조치", "boost": 2}}},
        {"match_phrase": {"section": {"query": "Risk", "boost": 2}}},
        {"match_phrase": {"section": {"query": "Issue", "boost": 2}}},
    ]

    # Intent-specific section boosts (cheap)
    it = (intent or "").upper()
    if it == "RELATION_IMPACT":
        should.extend(
            [
                {"match_phrase": {"section": {"query": "관련", "boost": 2}}},
                {"match_phrase": {"section": {"query": "연관", "boost": 2}}},
                {"match_phrase": {"section": {"query": "영향", "boost": 2}}},
                {"match_phrase": {"section": {"query": "파급", "boost": 2}}},
                {"match_phrase": {"section": {"query": "추적", "boost": 2}}},
            ]
        )

    # signals is nested – only add nested query when we have strong code-like tokens
    if codes:
        should.append(
            {
                "nested": {
                    "path": "signals",
                    "query": {"terms": {"signals.value": codes}},
                    "score_mode": "max",
                    "boost": 20,
                }
            }
        )

    # KG terms: softly boost chunks whose extracted signals match shared-entity keys.
    # Keep it bounded to avoid heavy queries.
    kg_terms = [str(x) for x in (kg_terms or []) if x]
    if kg_terms:
        kg_terms = _uniq_keep(kg_terms)[: int(os.getenv("GRAPH_KG_TERMS_MAX", "16"))]
        should.append(
            {
                "nested": {
                    "path": "signals",
                    "query": {"terms": {"signals.value": kg_terms}},
                    "score_mode": "max",
                    "boost": float((profile or {}).get("graph_kg_terms_boost") or os.getenv("GRAPH_KG_TERMS_BOOST", "8")),
                }
            }
        )

    
    # DocType hints: softly boost matching chunk doc_type (cheap)
    dt_boost = float((profile or {}).get("doc_type_boost_chunk") or os.getenv("DOC_TYPE_BOOST_CHUNK", "5"))
    for dt in _uniq_keep([str(x or "").strip().lower() for x in (preferred_doc_types or []) if str(x or "").strip()])[:5]:
        should.append({"term": {"doc_type": {"value": dt, "boost": dt_boost}}})

    # ABAC context boosting on chunk index (cheap)
    acl_boost_terms = _uniq_keep([str(x) for x in (acl_boost_terms or []) if str(x).strip()])[:20]
    if acl_boost_terms:
        base_abac = float((profile or {}).get("abac_acl_boost_chunk") or os.getenv("ABAC_ACL_BOOST_CHUNK", "3"))
        abac_boost = abac_boost_for_intent(
            intent,
            kind="chunk",
            base=base_abac,
            project_id=primary_project_id(project_ids),
        )
        should.append({"constant_score": {"filter": {"terms": {"acl": acl_boost_terms}}, "boost": float(abac_boost)}})

    kwargs = dict(
        index=env("ES_CHUNK_INDEX"),
        routing=_routing(project_ids, include_unassigned=include_unassigned),
        size=topn,
        query={"bool": {"must": must, "should": should, "filter": filters}},
        _source=[
            "chunk_id",
            "doc_id",
            "doc_type",
            "title",
            "section",
            "chunk_text",
            "security_level",
            "chunk_offset_start",
            "chunk_offset_end",
        ],
    )

    if highlight:
        kwargs["highlight"] = {
            "pre_tags": ["<em>"],
            "post_tags": ["</em>"],
            "fields": {
                "chunk_text": {"fragment_size": 180, "number_of_fragments": 1},
                "section": {"fragment_size": 120, "number_of_fragments": 1},
            },
        }

    r = es().search(**kwargs)
    hits = []
    docs = {}
    for i, h in enumerate(r["hits"]["hits"], start=1):
        s = h["_source"]
        if highlight and h.get("highlight"):
            s["_highlight"] = h.get("highlight")
        hits.append({"id": s["chunk_id"], "rank": i, "score": h["_score"]})
        docs[s["chunk_id"]] = s
    return hits, docs


def vec_search(qvec, tenant_id, project_id, sec_levels, topn=80):
    col = milvus()
    pname = partition_name(tenant_id, project_id)
    col.load(partition_names=[pname])
    sec_list = "[" + ",".join([f'"{x}"' for x in sec_levels]) + "]"
    expr = f'project_id == "{project_id}" and security_level in {sec_list}'
    res = col.search(
        [qvec],
        "embedding",
        {"metric_type": "IP", "params": {"ef": 128}},
        limit=topn,
        expr=expr,
        output_fields=["chunk_id", "doc_id", "security_level"],
        partition_names=[pname],
    )
    hits = []
    for i, h in enumerate(res[0], start=1):
        hits.append({"id": h.entity.get("chunk_id"), "rank": i, "score": float(h.score)})
    return hits


def run(
    query,
    embedder,
    tenant_id,
    project_id,
    acl_terms,
    sec_levels,
    topk=10,
    es_w=1.0,
    vec_w=1.0,
    include_approved_links=True,
    offset: int = 0,
    max_chunks_per_doc: int = 3,
    highlight: bool = False,
    debug: bool = False,
    rerank_enabled: bool | None = None,
    rerank_mode: str | None = None,
    rerank_force_llm: bool = False,
    # Graph augmentation controls (optional)
    intent: str | None = None,
    graph_enabled: bool | None = None,
    graph_mode: str | None = None,
    # Optional: apply planner-suggested time window filter (days)
    time_window_days: int | None = None,
    # Optional: allow separate semantic query for embeddings (LLM rewritten question)
    semantic_query: str | None = None,
    # Optional: query to use for reranking (prefer original or rewritten question)
    rerank_query: str | None = None,
    # Optional: multi-project / unscoped support
    project_ids: list[str] | None = None,
    include_unassigned: bool = False,
    user_id: str | None = None,
    # Optional: planner hints
    preferred_doc_types: list[str] | None = None,
    preferred_taxonomies: list[str] | None = None,
    acl_boost_terms: list[str] | None = None,
    acl_bypass: bool = False,
):
    """Hybrid search (BM25 + vector) + optional graph augmentation.

    Design goals:
    - Keep ES+vector as primary retrieval.
    - Use Neo4j KG as an *augmentation* layer for advanced questions:
      seed docs -> shared entity neighborhood -> expand doc pool slightly.
    - Hard limits + caching avoid overloading Neo4j.
    """
    offset = max(0, int(offset or 0))
    topk = max(1, int(topk or 10))
    max_chunks_per_doc = max(1, int(max_chunks_per_doc or 3))

    # Normalize project scope
    project_ids_eff = project_ids if project_ids is not None else ([str(project_id)] if project_id else None)
    p_scope = scope_key(project_ids_eff)

    # Ranking profile (AB-capable)
    profile_name, profile_params, profile_dbg = select_profile(
        tenant_id=str(tenant_id or ""),
        project_ids=project_ids_eff,
        user_id=user_id,
    )

    # 1) Candidate docs from ES index
    doc_ids, doc_meta = doc_candidates(
        query,
        tenant_id,
        project_ids_eff,
        acl_terms,
        sec_levels,
        120,
        time_window_days=time_window_days,
        intent=intent,
        preferred_doc_types=preferred_doc_types,
        preferred_taxonomies=preferred_taxonomies,
        acl_boost_terms=acl_boost_terms,
        include_unassigned=include_unassigned,
        profile=profile_params,
        acl_bypass=bool(acl_bypass),
    )

    # 2) KG augmentation: expand doc pool via shared entities
    graph_ctx = None
    use_graph, graph_decision = decide_graph(query, intent=intent, explicit=graph_enabled, mode=graph_mode)
    if use_graph and doc_ids:
        try:
            graph_ctx = expand_context(tenant_id, p_scope, doc_ids[:10], acl_terms, sec_levels, query, acl_bypass=bool(acl_bypass))
            added = graph_ctx.get("added_doc_ids") or []
            # Expand doc filter pool (append; keep ES ranking first)
            doc_ids = _uniq_keep(doc_ids + [x for x in added if x])
            # Fetch meta for added docs if missing
            missing = [d for d in added if d and d not in doc_meta]
            if missing:
                more_meta = fetch_doc_meta_by_ids(
                    tenant_id,
                    project_ids_eff,
                    acl_terms,
                    sec_levels,
                    missing,
                    time_window_days=time_window_days,
                    include_unassigned=include_unassigned,
                    acl_bypass=bool(acl_bypass),
                )
                doc_meta.update(more_meta)
        except Exception:
            graph_ctx = {"note": "graph_failed", "seed_docs": doc_ids[:10], "codes": extract_codes(query), "added_doc_ids": []}

    # Cap doc filter size to keep ES query sizes bounded
    doc_ids = doc_ids[: int(os.getenv("DOC_FILTER_MAX", "180"))]

    # 3) ES chunk hits (filtered by doc pool)
    kg_terms: list[str] = []
    if graph_ctx and isinstance(graph_ctx, dict):
        # Use top entity keys and query codes as soft boosters.
        try:
            kg_terms.extend([str(x) for x in (graph_ctx.get("codes") or [])])
        except Exception:
            pass
        try:
            kg_terms.extend([str(e.get("key")) for e in (graph_ctx.get("top_entities") or []) if isinstance(e, dict) and e.get("key")])
        except Exception:
            pass
        try:
            # shared_entities are like "Label:key"
            for r in (graph_ctx.get("related_docs") or [])[:10]:
                for se in (r.get("shared_entities") or [])[:3]:
                    if isinstance(se, str) and ":" in se:
                        kg_terms.append(se.split(":", 1)[1])
        except Exception:
            pass
        kg_terms = _uniq_keep([x for x in kg_terms if x])

    es_hits, chunk_docs = chunk_search(
        query,
        tenant_id,
        project_ids_eff,
        acl_terms,
        sec_levels,
        doc_ids,
        140,
        highlight=highlight,
        time_window_days=time_window_days,
        intent=intent,
        kg_terms=kg_terms,
        preferred_doc_types=preferred_doc_types,
        acl_boost_terms=acl_boost_terms,
        include_unassigned=include_unassigned,
        profile=profile_params,
        acl_bypass=bool(acl_bypass),
    )

    # 4) Vector hits (best-effort with failover)
    vec_hits = []
    vec_degraded = False
    vec_skip_reason = None

    # Fast failover: if Milvus was recently down, skip vector search for a short TTL.
    cached_down = cache.get("milvus_down", {"v": 1})
    if isinstance(cached_down, dict) and cached_down.get("down"):
        vec_degraded = True
        vec_skip_reason = "cached_down"
    elif not env_bool("VECTOR_SEARCH_ENABLED", "true"):
        vec_degraded = True
        vec_skip_reason = "disabled"
    elif not project_id:
        # We index vectors partitioned by project_id. If the request scope is multi/unscoped,
        # fall back to ES-only to avoid heavy multi-partition queries.
        vec_degraded = True
        vec_skip_reason = "no_project_scope"
    else:
        try:
            q_for_vec = (semantic_query or query or "").strip() or (query or "")
            qvec = embedder.embed([q_for_vec])[0].tolist()
            vec_hits = vec_search(qvec, tenant_id, project_id, sec_levels, 120)
        except Exception as e:
            vec_hits = []
            vec_degraded = True
            vec_skip_reason = "error"
            # Remember failure briefly to avoid repeated timeouts under outage.
            cache.set(
                "milvus_down",
                {"v": 1},
                {"down": True, "reason": str(e)[:160]},
                ttl=int(os.getenv("MILVUS_FAILOVER_TTL_SEC", "60")),
            )

    # 5) Fuse + rank
    fuse_k = min(220, max(60, (offset + topk) * 6))
    fused = rrf_fuse_with_scores(es_hits, vec_hits, topk=fuse_k, es_w=es_w, vec_w=vec_w)
    fused_ids = [x["id"] for x in fused]
    fused_score = {x["id"]: x["score"] for x in fused}

    es_score = {x["id"]: x.get("score") for x in es_hits}
    vec_score = {x["id"]: x.get("score") for x in vec_hits}

    # 6) Approved links (best-effort, small)
    approved_map = {}
    if include_approved_links and doc_ids:
        try:
            approved_map = approved_softlinks_for_docs(tenant_id, p_scope, doc_ids[:24], limit=10)
        except Exception:
            approved_map = {}

    results = []

    # doc-level cards (prefer code-linked docs when possible)
    # Prefer docs with meta; then take up to 2 cards.
    doc_cards_ids = [d for d in doc_ids if d in doc_meta][:2]
    if graph_ctx and (graph_ctx.get("code_docs") or []):
        code_docs = [d for d in (graph_ctx.get("code_docs") or []) if d in doc_meta]
        doc_cards_ids = _uniq_keep(code_docs + doc_cards_ids + doc_ids)[:2]

    for did in doc_cards_ids:
        m = doc_meta.get(did, {})
        results.append(
            {
                "type": "doc",
                "doc_id": did,
                "title": m.get("title"),
                "summary": m.get("summary", ""),
                "security_level": m.get("security_level"),
                "doc_meta": m,
                "approved_softlinks": approved_map.get(did, []),
            }
        )

    # 7) chunk results (diversified + paginated)
    chunk_items = []
    per_doc_cnt = {}

    # Precompute query-side signals for lightweight feature scoring
    q_codes = [c.upper() for c in (extract_codes(query) or [])]
    ql = (query or "").lower()
    want_sec_terms = [k for k in ["원인","대책","조치","지연","리스크","이슈","risk","issue","action","mitigation"] if k in ql]
    pref_doc_types = set([str(x or "").strip().lower() for x in (preferred_doc_types or []) if str(x or "").strip()])
    kg_terms_low = [str(x or "").strip().lower() for x in (kg_terms or []) if str(x or "").strip()]

    for cid in fused_ids:
        s = chunk_docs.get(cid)
        if not s:
            continue
        did = s["doc_id"]
        per_doc_cnt.setdefault(did, 0)
        if per_doc_cnt[did] >= max_chunks_per_doc:
            continue
        per_doc_cnt[did] += 1

        # Prefer highlight fragment when requested
        frag = None
        if highlight and s.get("_highlight"):
            hl = s.get("_highlight") or {}
            if isinstance(hl.get("chunk_text"), list) and hl["chunk_text"]:
                frag = hl["chunk_text"][0]
            elif isinstance(hl.get("section"), list) and hl["section"]:
                frag = hl["section"][0]

        # Rerank snippet: prefer highlight fragment if present; otherwise use a small fragment around codes/terms.
        rr_sn_chars = int(os.getenv("RERANK_LLM_SNIPPET_CHARS", "280"))
        rr_raw = frag if frag else _fragment_for_rerank((s.get("chunk_text", "") or ""), query, max_chars=rr_sn_chars)
        rr_raw = re.sub(r"<[^>]+>", "", rr_raw)  # strip <em> tags from highlights
        rr_snippet = snippet_by_security(rr_raw, s.get("security_level"))

        # Lightweight feature signals for better rerank (no extra calls)
        dm = doc_meta.get(did, {}) or {}
        refs = (dm.get("refs") or {}) if isinstance(dm, dict) else {}
        sigs = (dm.get("signals") or []) if isinstance(dm, dict) else []
        ref_vals = []
        for k in ["drawing_no", "co_no", "ncr_no", "rfi_no", "activity_id"]:
            v = (refs or {}).get(k)
            if isinstance(v, list):
                ref_vals.extend([str(x) for x in v if x])
            elif v:
                ref_vals.append(str(v))
        sig_vals = [str(x.get("value")) for x in (sigs or []) if isinstance(x, dict) and x.get("value")]
        hay_u = (" ".join([str(s.get("title") or ""), str(s.get("section") or ""), str(s.get("chunk_text") or ""), " ".join(ref_vals), " ".join(sig_vals)])).upper()
        hay_l = (" ".join([str(s.get("title") or ""), str(s.get("section") or ""), str(s.get("chunk_text") or ""), " ".join(ref_vals), " ".join(sig_vals)])).lower()

        code_match = 0
        if q_codes:
            for c in q_codes[:8]:
                if c and c in hay_u:
                    code_match += 1

        kg_overlap = 0
        if kg_terms_low:
            for t in kg_terms_low[:16]:
                if t and t in hay_l:
                    kg_overlap += 1

        sec = str(s.get("section") or "")
        sec_l = sec.lower()
        section_match = 0
        for k in want_sec_terms[:6]:
            if k and k in sec_l:
                section_match += 1

        dt = str((dm.get("doc_type") if isinstance(dm, dict) else None) or s.get("doc_type") or "").strip().lower()
        doc_type_match = 1 if (dt and dt in pref_doc_types) else 0

        base_sc = float(fused_score.get(cid, 0.0) or 0.0)
        # Keep weights simple; code match dominates for CODE_LOOKUP.
        feature_score = base_sc
        fw = (profile_params.get("feature_weights") or {}) if isinstance(profile_params, dict) else {}
        w_code = float(fw.get("code_match") or os.getenv("RERANK_CODE_MATCH_WEIGHT", "2.0"))
        w_sec = float(fw.get("section_match") or os.getenv("RERANK_SECTION_MATCH_WEIGHT", "0.35"))
        w_kg = float(fw.get("kg_overlap") or os.getenv("RERANK_KG_OVERLAP_WEIGHT", "0.25"))
        w_dt = float(fw.get("doc_type_match") or os.getenv("RERANK_DOC_TYPE_MATCH_WEIGHT", "0.6"))
        if q_codes:
            feature_score += w_code * min(code_match, 3)
        feature_score += w_sec * float(section_match)
        feature_score += w_kg * float(min(kg_overlap, 4))
        feature_score += w_dt * float(doc_type_match)


        chunk_items.append(
            {
                "type": "chunk",
                "chunk_id": cid,
                "doc_id": did,
                "title": s.get("title"),
                "section": s.get("section"),
                "chunk_offset_start": s.get("chunk_offset_start"),
                "chunk_offset_end": s.get("chunk_offset_end"),
                "snippet": frag if frag else snippet_by_security((s.get("chunk_text", "") or "")[:800], s.get("security_level")),
                "rerank_snippet": (rr_snippet or "")[:rr_sn_chars],
                "highlight": (s.get("_highlight") if highlight else None),
                "security_level": s.get("security_level"),
                "doc_meta": doc_meta.get(did, {}),
                "approved_softlinks": approved_map.get(did, []),
                "fused_score": fused_score.get(cid, 0.0),
                "es_score": es_score.get(cid),
                "vec_score": vec_score.get(cid),
                # Lightweight ranking features (no extra calls)
                "code_match": int(code_match),
                "kg_overlap": int(kg_overlap),
                "section_match": int(section_match),
                "doc_type_match": int(doc_type_match),
                "feature_score": float(feature_score),
            }
        )

    # Optional: lightweight feature-based pre-sort (improves usefulness even without LLM rerank)
    if env_bool("HYBRID_FEATURE_RERANK_ENABLED", "true"):
        chunk_items.sort(key=lambda x: float(x.get("feature_score") or x.get("fused_score") or 0.0), reverse=True)


    # Optional: section diversity to improve usefulness for synthesis queries
    if env_bool("SEARCH_SECTION_DIVERSITY_ENABLED", "true"):
        max_per_section = int((profile_params or {}).get("section_diversity_max_per_section") or os.getenv("SEARCH_MAX_PER_SECTION", "5"))
        diversified = _diversify_sections(chunk_items, max_per_section=max_per_section)
        # If too aggressive, fall back to original
        if len(diversified) >= min(len(chunk_items), max(20, topk * 2)):
            chunk_items = diversified

    total_chunks = len(chunk_items)
    chunk_items = chunk_items[offset : offset + topk]
    results.extend(chunk_items)

    rr_q = (rerank_query or query or "").strip() or (query or "")
    rr = rerank_apply(rr_q, results, enabled=rerank_enabled, mode=rerank_mode, force_llm=rerank_force_llm)

    graph_used = bool(use_graph and graph_ctx and (graph_ctx or {}).get("note") != "graph_failed")

    out = {
        "rerank_mode": rr["mode"],
        "results": rr["results"],
        "page": {"offset": offset, "topk": topk, "total_candidates": total_chunks},
        "degraded": {"vector": vec_degraded, "vector_reason": vec_skip_reason},
        "graph": {
            "used": graph_used,
            "decision": graph_decision,
            "context": graph_ctx,
        }
        if use_graph
        else {"used": False, "decision": graph_decision, "context": None},
    }
    if debug:
        out["debug"] = {
            "vec_degraded": vec_degraded,
            "vec_skip_reason": vec_skip_reason,
            "es_w": es_w,
            "vec_w": vec_w,
            "fuse_k": fuse_k,
            "doc_candidates": len(doc_meta),
            "es_chunk_hits": len(es_hits),
            "vec_hits": len(vec_hits),
            "graph_used": graph_used,
            "graph_decision": graph_decision,
            "graph_added_docs": (len((graph_ctx or {}).get("added_doc_ids") or [])) if graph_ctx else 0,
            "ranking_profile": profile_dbg,
        }
    return out
