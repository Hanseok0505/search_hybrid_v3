from __future__ import annotations

import datetime as _dt
import os
import time
from typing import Any, Dict, Tuple

from src.agent.schemas import QueryPlan, RoutePlan
from src.agent.prompts import planner_system_prompt, planner_user_prompt
from src.common.redis_cache import cache
from src.common.config import env_bool
from src.llm.gateway import gateway
from src.search.intent_router import detect as rule_intent
from src.search.query_expansion import expand_query as rule_expand
from src.common.metrics import PLANNER_CALLS, PLANNER_LAT
from src.common.term_catalog import detect_hints



def _infer_doc_type_hints(query: str) -> list[str]:
    """Infer likely doc_type/taxonomy targets from the query (rule-based, cheap).

    Doc types follow config/taxonomy_rules.yaml values.
    """
    q = (query or "")
    ql = q.lower()
    hints: list[str] = []

    def add(x: str):
        if x and x not in hints:
            hints.append(x)

    # Explicit codes
    if "co-" in ql or "change order" in ql or "설계변경" in ql or "변경계약" in ql:
        add("change_order")
    if "ncr-" in ql or "부적합" in ql or "시정조치" in ql:
        add("ncr")
    if "rfi-" in ql or "정보요청" in ql or "질의" in ql or "문의" in ql:
        add("rfi")
    # Common doc types
    if "회의록" in ql or "minutes" in ql or "미팅" in ql or "회의" in ql:
        add("meeting_minutes")
    if "주간" in ql or "주간보고" in ql or "weekly" in ql:
        add("weekly_report")
    if "공정표" in ql or "s-curve" in ql or "s curve" in ql or "schedule" in ql or "bar chart" in ql:
        add("schedule")
    if "내역서" in ql or "boq" in ql or "단가" in ql or "수량" in ql:
        add("boq")
    if "도면" in ql or "drawing" in ql or "샵도" in ql:
        add("drawing")

    # Patterns for drawing numbers (A-/S-/M-/E-)
    if any(p in q for p in ["A-", "S-", "M-", "E-"]):
        add("drawing")

    return hints[:5]




def _vector_available() -> bool:
    """Best-effort capability check for vector search.

    - Respects VECTOR_SEARCH_ENABLED.
    - Respects recent failover cache set by hybrid_search (milvus_down).
    """
    if not env_bool("VECTOR_SEARCH_ENABLED", "true"):
        return False
    cached_down = cache.get("milvus_down", {"v": 1})
    if isinstance(cached_down, dict) and cached_down.get("down"):
        return False
    return True


def _today_iso() -> str:
    # Asia/Seoul isn't always available in minimal containers; use localtime assumption.
    now = _dt.datetime.now(_dt.timezone.utc).astimezone()
    return now.date().isoformat()


def _fallback_plan(query: str) -> QueryPlan:
    intent = rule_intent(query)
    expanded, added = rule_expand(query, intent=intent)
    # Simple weights
    es_w = 1.0
    vec_w = 1.0
    if intent == "CODE_LOOKUP":
        es_w, vec_w = 1.6, 0.8
    elif intent == "EXPLAIN_SUMMARY":
        es_w, vec_w = 1.0, 1.2

    # Failover: if vector search is down, rely on BM25 only.
    if not _vector_available():
        vec_w = 0.0
        es_w = max(es_w, 1.2)

    return QueryPlan(
        intent=intent,  # type: ignore
        rewritten_question=query,
        lexical_query=expanded,
        semantic_query=query,
        expansions=added,
        preferred_doc_types=_infer_doc_type_hints(query),
        preferred_taxonomies=_infer_doc_type_hints(query),
        route=RoutePlan(use_graph=True, graph_mode="auto", rerank_mode="heuristic", es_weight=es_w, vec_weight=vec_w),
        notes="fallback_rule_based",
    )


def plan_query(
    query: str,
    *,
    tenant_id: str | None = None,
    project_scope: str | None = None,
    mode: str = "auto",
) -> Tuple[QueryPlan, Dict[str, Any]]:
    """LLM-assisted intent + query planning.

    Returns (plan, debug)
    """
    t0 = time.time()
    q = (query or "").strip()
    if not q:
        p = _fallback_plan("")
        PLANNER_CALLS.labels(mode=str(mode), outcome="empty").inc()
        PLANNER_LAT.labels(mode=str(mode), outcome="empty").observe(time.time() - t0)
        return p, {"planner": "empty"}

    # Gate
    mode = (mode or os.getenv("PLANNER_MODE", "auto")).strip().lower()
    if mode in ("off", "disabled", "false"):
        p = _fallback_plan(q)
        PLANNER_CALLS.labels(mode=str(mode), outcome="disabled").inc()
        PLANNER_LAT.labels(mode=str(mode), outcome="disabled").observe(time.time() - t0)
        return p, {"planner": "disabled"}

    # Cache
    cache_key = {"q": q, "mode": mode, "tenant_id": tenant_id, "project_scope": project_scope, "v": 5}
    cached = cache.get("plan", cache_key)
    if isinstance(cached, dict):
        try:
            plan = QueryPlan.model_validate(cached.get("plan") or {})
            dbg = cached.get("debug") or {}
            dbg["cache"] = True
            PLANNER_CALLS.labels(mode=str(mode), outcome="cache_hit").inc()
            PLANNER_LAT.labels(mode=str(mode), outcome="cache_hit").observe(time.time() - t0)
            return plan, dbg
        except Exception:
            pass

    # Decide whether to call LLM in auto mode
    if mode == "auto":
        # For short/simple code queries, rule-based is often enough.
        # Keep LLM for longer/relational questions.
        if len(q) < int(os.getenv("PLANNER_AUTO_MIN_CHARS", "10")):
            p = _fallback_plan(q)
            PLANNER_CALLS.labels(mode=str(mode), outcome="auto_skip_short").inc()
            PLANNER_LAT.labels(mode=str(mode), outcome="auto_skip_short").observe(time.time() - t0)
            return p, {"planner": "auto_skip_short"}

    if not gateway.enabled:
        p = _fallback_plan(q)
        PLANNER_CALLS.labels(mode=str(mode), outcome="llm_unavailable").inc()
        PLANNER_LAT.labels(mode=str(mode), outcome="llm_unavailable").observe(time.time() - t0)
        return p, {"planner": "llm_unavailable"}

    sys = planner_system_prompt()
    term_hints = detect_hints(q)
    usr = planner_user_prompt(q, _today_iso(), term_hints=term_hints)

    dbg: Dict[str, Any] = {"planner": "llm", "mode": mode, "term_hints": term_hints}
    try:
        obj = gateway.chat_json(
            [
                {"role": "system", "content": sys},
                {"role": "user", "content": usr},
            ],
            max_tokens=int(os.getenv("PLANNER_MAX_TOKENS", "420")),
            temperature=float(os.getenv("PLANNER_TEMPERATURE", "0.0")),
            timeout=int(os.getenv("PLANNER_TIMEOUT_SEC", "20")),
        )
        plan = QueryPlan.model_validate(obj)

        # Keep small: attach hints for retrieval-time boosting.
        try:
            plan.debug = dict(plan.debug or {})
            plan.debug["term_hints"] = term_hints
        except Exception:
            pass

        # Safety normalization
        if not plan.rewritten_question:
            plan.rewritten_question = q
        if not plan.semantic_query:
            plan.semantic_query = plan.rewritten_question
        if not plan.lexical_query:
            # Combine rewritten + expansions
            plan.lexical_query = (plan.rewritten_question + " " + " ".join(plan.expansions or [])).strip()
        # Hard caps
        plan.expansions = [str(x)[:60] for x in (plan.expansions or []) if str(x).strip()][:8]
        plan.search_queries = [str(x)[:160] for x in (plan.search_queries or []) if str(x).strip()][:3]

        # Normalize doc_type/taxonomy hints (optional)
        allowed_doc_types = {"drawing","change_order","ncr","rfi","meeting_minutes","weekly_report","schedule","boq","unknown"}
        def _norm_list(xs):
            out2=[]
            seen=set()
            for x in xs or []:
                x2=str(x or "").strip().lower()
                if not x2 or x2 in seen:
                    continue
                # allow either exact doc_type or taxonomy synonym (treat same)
                if x2 not in allowed_doc_types:
                    continue
                seen.add(x2)
                out2.append(x2)
            return out2

        plan.preferred_doc_types = _norm_list(getattr(plan, "preferred_doc_types", None))
        plan.preferred_taxonomies = _norm_list(getattr(plan, "preferred_taxonomies", None))
        # If LLM didn't set hints, infer cheaply from query
        if not plan.preferred_doc_types:
            plan.preferred_doc_types = _infer_doc_type_hints(q)
        if not plan.preferred_taxonomies:
            plan.preferred_taxonomies = _infer_doc_type_hints(q)

        # Merge rule-based expansions (cheap) unless disabled
        if env_bool("RULE_QUERY_EXPANSION_ALSO", "true"):
            base_intent = rule_intent(q)
            expanded_rule, added_rule = rule_expand(q, intent=base_intent)
            # Only add the rule terms (avoid duplicating full expanded query)
            extra = []
            seen = set([t.lower() for t in (plan.expansions or [])])
            for t in added_rule:
                if t.lower() in seen:
                    continue
                extra.append(t)
                seen.add(t.lower())
            plan.expansions = (plan.expansions or []) + extra
            plan.expansions = plan.expansions[:8]
            # If LLM did not provide lexical_query, keep rule expanded.
            if plan.lexical_query.strip() == plan.rewritten_question.strip() and expanded_rule != q:
                plan.lexical_query = expanded_rule

        # Capability-aware routing (failover)
        vec_ok = _vector_available()
        dbg["vector_available"] = vec_ok
        if not vec_ok:
            try:
                plan.route.vec_weight = 0.0
                plan.route.es_weight = float(max(float(plan.route.es_weight or 1.0), 1.2))
            except Exception:
                plan.route.vec_weight = 0.0
                plan.route.es_weight = 1.2
            # Keep a short note for debug; avoid user-facing noise.
            plan.notes = (plan.notes or "")[:120]
            if "vector_down" not in (plan.notes or ""):
                plan.notes = (plan.notes + " | vector_down").strip(" |")

        # Cache
        cache.set("plan", cache_key, {"plan": plan.model_dump(), "debug": dbg}, ttl=int(os.getenv("CACHE_TTL_PLAN", "300")))
        PLANNER_CALLS.labels(mode=str(mode), outcome="success").inc()
        PLANNER_LAT.labels(mode=str(mode), outcome="success").observe(time.time() - t0)
        return plan, dbg
    except Exception as e:
        dbg["error"] = str(e)[:200]
        p = _fallback_plan(q)
        p.notes = "fallback_after_planner_error"
        PLANNER_CALLS.labels(mode=str(mode), outcome="error").inc()
        PLANNER_LAT.labels(mode=str(mode), outcome="error").observe(time.time() - t0)
        return p, dbg