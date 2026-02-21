from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


Intent = Literal[
    "CODE_LOOKUP",
    "EXPLAIN_SUMMARY",
    "RELATION_IMPACT",
    "FACT_LOOKUP",
    "GENERAL_SEARCH",
]


class RoutePlan(BaseModel):
    use_graph: bool = True
    graph_mode: Literal["auto", "always", "off"] = "auto"
    rerank_mode: Literal["disabled", "heuristic", "llm"] = "llm"
    # weights for RRF fusion
    es_weight: float = 1.0
    vec_weight: float = 1.0


class QueryPlan(BaseModel):
    intent: Intent = "GENERAL_SEARCH"
    rewritten_question: str = ""
    lexical_query: str = ""
    semantic_query: str = ""
    expansions: List[str] = Field(default_factory=list)
    # Optional doc_type/taxonomy hints for routing/boosting
    preferred_doc_types: List[str] = Field(default_factory=list)
    preferred_taxonomies: List[str] = Field(default_factory=list)
    # Optional multi-query; keep short to avoid heavy load.
    search_queries: List[str] = Field(default_factory=list)
    # Optional time window suggestion for filtering (days). Not enforced unless enabled.
    time_window_days: Optional[int] = None
    route: RoutePlan = Field(default_factory=RoutePlan)
    notes: Optional[str] = None

    # Raw debug payload (kept small)
    debug: Dict[str, Any] = Field(default_factory=dict)
