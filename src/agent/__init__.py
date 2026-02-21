"""LLM-assisted retrieval and QA agents.

We keep the core retrieval engines (ES+Milvus) as primary.
LangChain/LangGraph are used for:
- intent analysis + routing
- question rewriting
- query expansion
- answer synthesis (and optional refinement)

The agent is designed to degrade gracefully:
- If LangChain/LangGraph not installed, fall back to sequential execution.
- If LLM unavailable, fall back to rule-based intent/expansion and heuristic rerank.
"""
