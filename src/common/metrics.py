"""Shared Prometheus metrics.

Why a shared module?
- The Prometheus client registers metrics globally per process.
- Defining the same metric name in multiple modules raises errors.

Keep label cardinality low. Use only small enumerations.
"""

from __future__ import annotations

from prometheus_client import Counter, Histogram


# Planner
PLANNER_CALLS = Counter(
    "planner_calls_total",
    "Planner calls",
    ["mode", "outcome"],
)
PLANNER_LAT = Histogram(
    "planner_latency_seconds",
    "Planner latency",
    ["mode", "outcome"],
)


# Rerank
RERANK_CALLS = Counter(
    "rerank_calls_total",
    "Rerank calls",
    ["mode", "outcome"],
)
RERANK_LAT = Histogram(
    "rerank_latency_seconds",
    "Rerank latency",
    ["mode", "outcome"],
)


# Graph augmentation
GRAPH_CALLS = Counter(
    "graph_calls_total",
    "Graph augmentation calls",
    ["outcome"],
)
GRAPH_LAT = Histogram(
    "graph_latency_seconds",
    "Graph augmentation latency",
    ["outcome"],
)


# Answer quality / retries
ANSWER_RETRY_CALLS = Counter(
    "answer_retry_total",
    "Answer retry attempts",
    ["outcome"],
)


# Ranking profile selection (keep label cardinality low)
RANK_PROFILE_SELECTED = Counter(
    "ranking_profile_selected_total",
    "Ranking profile selection",
    ["profile", "scope_type"],
)
