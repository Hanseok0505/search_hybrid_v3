#!/usr/bin/env python
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections import Counter
from typing import Any, Dict, List, Tuple

import yaml

from src.common.config import env, env_bool
from src.llm.gateway import gateway

try:
    import redis  # type: ignore
except Exception:
    redis = None


TOKEN_RE = re.compile(r"[A-Za-z0-9가-힣_+/.-]{2,}")


def load_yaml(path: str) -> dict:
    if not path or not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def save_yaml(path: str, obj: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(obj, f, sort_keys=False, allow_unicode=True)


def get_existing_triggers(*paths: str) -> set:
    out = set()
    for p in paths:
        cfg = load_yaml(p)
        for r in (cfg.get("rules") or []):
            trig = str(r.get("trigger") or "").strip()
            if trig:
                out.add(trig.lower())
    return out


def mine_queries_from_stream(r, stream: str, max_items: int = 5000) -> List[str]:
    if r is None:
        return []
    try:
        rows = r.xrevrange(stream, count=int(max_items))
    except Exception:
        return []
    out = []
    for _id, data in rows:
        try:
            q = data.get(b"query") or data.get("query")
            if isinstance(q, bytes):
                q = q.decode("utf-8", errors="ignore")
            q = str(q or "").strip()
            if q:
                out.append(q)
        except Exception:
            continue
    return out


def extract_candidates(queries: List[str], stop: set) -> List[Tuple[str, int]]:
    cnt = Counter()
    for q in queries:
        for tok in TOKEN_RE.findall(q):
            t = tok.strip()
            if len(t) < 2:
                continue
            # ignore pure numbers
            if t.isdigit():
                continue
            # ignore very common stopwords
            if t.lower() in stop:
                continue
            cnt[t] += 1
    # prioritize abbreviations (uppercase) and mixed tokens
    scored = []
    for t, c in cnt.most_common(500):
        bonus = 0.0
        if t.isupper() and 2 <= len(t) <= 8:
            bonus += 3.0
        if any(ch.isdigit() for ch in t) and any(ch.isalpha() for ch in t):
            bonus += 2.0
        if any("가" <= ch <= "힣" for ch in t) and any(ch.isalpha() for ch in t):
            bonus += 1.0
        scored.append((t, c, c + bonus))
    scored.sort(key=lambda x: x[2], reverse=True)
    return [(t, int(c)) for t, c, _ in scored[:40]]


def llm_generate_rules(triggers: List[str]) -> Dict[str, List[str]]:
    if not gateway.enabled:
        raise RuntimeError("LLM not configured (LLM_API_BASE/KEY/MODEL)")
    sys_msg = (
        "You are a construction-domain search engineer.\n"
        "Task: Propose query-expansion synonyms for abbreviations/terms seen in search logs.\n"
        "Rules:\n"
        "- For each trigger term, output up to 6 expansion terms.\n"
        "- Include Korean + English where appropriate.\n"
        "- Avoid overly generic terms.\n"
        "- Output JSON only: {\"trigger\": [\"exp1\", ...], ...}\n"
    )
    user_msg = (
        "Triggers:\n"
        + "\n".join([f"- {t}" for t in triggers])
        + "\n\nReturn JSON mapping each trigger to expansions."
    )
    obj = gateway.chat_json(
        [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ],
        max_tokens=int(os.getenv("QUERY_EXPANSION_AUTO_LLM_MAX_TOKENS", "700")),
        temperature=float(os.getenv("QUERY_EXPANSION_AUTO_LLM_TEMPERATURE", "0.0")),
    )
    out: Dict[str, List[str]] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                continue
            if isinstance(v, list):
                out[k.strip()] = [str(x).strip() for x in v if str(x).strip()][:6]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-items", type=int, default=int(os.getenv("QUERY_LOG_MINE_MAX", "5000")))
    ap.add_argument("--no-llm", action="store_true", help="Do not call LLM; only mine triggers (writes empty expansions).")
    args = ap.parse_args()

    if redis is None:
        print("redis not installed; cannot mine stream.", file=sys.stderr)
        sys.exit(2)

    r = redis.from_url(env("REDIS_URL", "redis://localhost:6379/0"))
    stream = env("QUERY_LOG_STREAM", "queries")
    queries = mine_queries_from_stream(r, stream, max_items=args.max_items)
    if not queries:
        print("No queries found in Redis stream.")
        sys.exit(0)

    manual = env("QUERY_EXPANSION_PATH", "config/query_expansion.yaml")
    auto_path = env("QUERY_EXPANSION_AUTO_PATH", "config/query_expansion_auto.yaml")
    existing = get_existing_triggers(manual, auto_path)

    stop = {
        "the","a","an","and","or","of","to","in","for","on","at","is","are",
        "이번","관련","자료","문서","찾아","해줘","주세요","있어","없어","어떻게","왜",
    }
    candidates = extract_candidates(queries, stop)
    triggers = [t for t, c in candidates if t.lower() not in existing][:25]
    print(f"mined candidates={len(candidates)} new_triggers={len(triggers)}")

    rules: List[dict] = []
    generated: Dict[str, List[str]] = {}
    if triggers and not args.no_llm:
        generated = llm_generate_rules(triggers)

    for t in triggers:
        adds = generated.get(t) or []
        if not adds:
            # fallback: self include, keep empty list (still helpful for operator review)
            adds = []
        rules.append({"trigger": t, "add": adds})

    out = {
        "version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "rules": rules,
    }
    save_yaml(auto_path, out)
    print(f"Wrote {auto_path} with {len(rules)} rules.")


if __name__ == "__main__":
    main()
