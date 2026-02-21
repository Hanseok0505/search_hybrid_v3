#!/usr/bin/env python
from __future__ import annotations

import argparse
import os
import sys
import time

import yaml

from src.common.config import env
from src.ops.term_catalog_miner import connect_redis, mine_queries_from_stream, mine_term_catalog_suggestions, mine_unmapped_tokens


def save_yaml(path: str, obj: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(obj, f, sort_keys=False, allow_unicode=True)


def save_md(path: str, md: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(md)


def main():
    ap = argparse.ArgumentParser(description="Mine term-catalog synonym suggestions from Redis query logs (no LLM).")
    ap.add_argument("--max-items", type=int, default=int(os.getenv("TERM_CATALOG_MINE_MAX", "5000")))
    ap.add_argument("--min-count", type=int, default=int(os.getenv("TERM_CATALOG_MIN_COUNT", "3")))
    ap.add_argument("--topk", type=int, default=int(os.getenv("TERM_CATALOG_TOPK", "12")))
    ap.add_argument("--out-dir", type=str, default=os.getenv("TERM_CATALOG_REPORT_DIR", "reports"))
    args = ap.parse_args()

    r = connect_redis()
    if r is None:
        print("redis not installed or REDIS_URL invalid; cannot mine stream.", file=sys.stderr)
        sys.exit(2)

    stream = env("QUERY_LOG_STREAM", "queries")
    queries = mine_queries_from_stream(r, stream, max_items=args.max_items)
    if not queries:
        print("No queries found in Redis stream.")
        sys.exit(0)

    term_path = env("TERM_CATALOG_PATH", "config/term_catalog.yaml")
    suggestions, examples = mine_term_catalog_suggestions(
        queries,
        term_catalog_path=term_path,
        min_count=args.min_count,
        topk=args.topk,
    )
    unmapped = mine_unmapped_tokens(queries)

    gen_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    out_yaml = {
        "version": 1,
        "generated_at": gen_at,
        "source": {"stream": stream, "max_items": args.max_items},
        "suggestions": suggestions,
        "examples": examples,
        "unmapped_tokens": [{"token": t, "count": c} for t, c in unmapped],
    }

    ypath = os.path.join(args.out_dir, "term_catalog_suggestions.yaml")
    save_yaml(ypath, out_yaml)

    # markdown report
    lines = []
    lines.append(f"# Term Catalog Suggestions (no LLM)\n")
    lines.append(f"- generated_at: {gen_at}\n")
    lines.append(f"- stream: `{stream}`\n")
    lines.append(f"- max_items: {args.max_items}\n")
    lines.append(f"- min_count: {args.min_count}\n")
    lines.append("\n")

    for dim in ["departments", "sites", "trades"]:
        lines.append(f"## {dim}\n")
        by_canon = suggestions.get(dim) or {}
        if not by_canon:
            lines.append("(no suggestions)\n\n")
            continue
        for canon, toks in by_canon.items():
            lines.append(f"### {canon}\n")
            for tok, cnt in (toks or {}).items():
                exs = ((examples.get(dim) or {}).get(canon) or {}).get(tok) or []
                ex_str = " / ".join([f"`{e}`" for e in exs[:3]])
                lines.append(f"- `{tok}`: {cnt}  {('— ' + ex_str) if ex_str else ''}")
            lines.append("\n")

    if unmapped:
        lines.append("## Unmapped frequent tokens\n")
        lines.append("These tokens appear frequently but did not match any existing dept/site/trade hints.\n")
        for t, c in unmapped[:30]:
            lines.append(f"- `{t}`: {c}")
        lines.append("\n")

    mpath = os.path.join(args.out_dir, "term_catalog_suggestions.md")
    save_md(mpath, "\n".join(lines) + "\n")

    print(f"Wrote:\n- {ypath}\n- {mpath}")


if __name__ == "__main__":
    main()
