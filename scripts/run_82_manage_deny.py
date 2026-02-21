#!/usr/bin/env python
from __future__ import annotations

import argparse
import json
import os
import sys

from src.common.config import env
from src.ops.deny_manager import add_deny, remove_deny, list_deny


def main():
    ap = argparse.ArgumentParser(description="Manage deny terms for a document (updates ES doc+chunks and optional Neo4j).")
    ap.add_argument("action", choices=["list", "add", "remove"], help="Operation")
    ap.add_argument("--tenant", default=env("TENANT_ID"), help="Tenant id (default TENANT_ID)")
    ap.add_argument("--doc-id", required=True, help="Document id")
    ap.add_argument("--term", action="append", default=[], help="Term to deny (repeatable). Accepts base term (e.g., user:U1) or full deny term (deny:user:U1).")
    ap.add_argument("--no-chunks", action="store_true", help="Do not propagate to chunk index")
    ap.add_argument("--no-graph", action="store_true", help="Do not update Neo4j Document.acl")
    ap.add_argument("--dry-run", action="store_true", help="Show planned changes without updating")
    args = ap.parse_args()

    if args.action == "list":
        out = list_deny(tenant_id=args.tenant, doc_id=args.doc_id)
    elif args.action == "add":
        out = add_deny(
            tenant_id=args.tenant,
            doc_id=args.doc_id,
            deny_terms=args.term,
            propagate_chunks=not args.no_chunks,
            update_graph=not args.no_graph,
            dry_run=args.dry_run,
        )
    else:
        out = remove_deny(
            tenant_id=args.tenant,
            doc_id=args.doc_id,
            deny_terms=args.term,
            propagate_chunks=not args.no_chunks,
            update_graph=not args.no_graph,
            dry_run=args.dry_run,
        )

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
