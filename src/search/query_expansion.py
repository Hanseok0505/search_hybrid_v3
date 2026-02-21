from __future__ import annotations

import os
import re
from functools import lru_cache
from typing import Tuple, List, Dict, Any

import yaml

from src.common.config import env, env_bool
from src.common.term_catalog import detect_hints, primary_label

TOKEN_RE = re.compile(r"\s+")

@lru_cache(maxsize=32)
def _load_rules(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}

def expand_query(q: str, intent: str | None = None) -> Tuple[str, List[str]]:
    """Lightweight query expansion (rule-based).

    - No LLM dependency.
    - Applied at query-time only.
    - Returns (expanded_query, added_terms)
    """
    if not env_bool("QUERY_EXPANSION_ENABLED", "true"):
        return q, []

    path = env("QUERY_EXPANSION_PATH", "config/query_expansion.yaml")
    if not os.path.exists(path):
        return q, []

    cfg = _load_rules(path)
    # Optional: auto-generated expansions mined from query logs
    auto_path = env("QUERY_EXPANSION_AUTO_PATH", "config/query_expansion_auto.yaml")
    if auto_path and os.path.exists(auto_path):
        try:
            auto_cfg = _load_rules(auto_path)
            cfg["rules"] = list(cfg.get("rules") or []) + list((auto_cfg or {}).get("rules") or [])
        except Exception:
            pass
    max_added = int(env("QUERY_EXPANSION_MAX_ADDED_TERMS", str(cfg.get("max_added_terms_default", 6))))

    q0 = (q or "").strip()
    if not q0:
        return q0, []

    added: List[str] = []
    low = q0.lower()

    for r in (cfg.get("rules") or []):
        trig = str(r.get("trigger", "")).strip()
        if not trig:
            continue
        # trigger match: substring (case-insensitive for latin)
        if trig.lower() in low or trig in q0:
            for t in (r.get("add") or []):
                t = str(t).strip()
                if not t:
                    continue
                if t.lower() in low:
                    continue
                added.append(t)
                if len(added) >= max_added:
                    break
        if len(added) >= max_added:
            break

    # Lightweight taxonomy-aware additions (no extra dependencies):
    # If the query mentions department/site/trade synonyms, add the representative label.
    # This helps BM25 recall when documents mostly use Korean labels.
    try:
        hints = detect_hints(q0)
        for dim, ids in (hints or {}).items():
            for cid in (ids or [])[:3]:
                lab = primary_label(dim, cid)
                if not lab:
                    continue
                # Avoid duplicates
                if lab.lower() in low:
                    continue
                added.append(lab)
                if len(added) >= max_added:
                    break
            if len(added) >= max_added:
                break
    except Exception:
        pass

    # De-dup preserve order
    seen=set()
    uniq=[]
    for t in added:
        if t in seen:
            continue
        seen.add(t)
        uniq.append(t)

    if not uniq:
        return q0, []

    # Combine: original + added terms as OR-ish bag (works for BM25 and embedding inputs)
    expanded = q0 + " " + " ".join(uniq)
    return expanded, uniq
