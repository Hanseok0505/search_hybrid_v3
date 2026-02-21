import os
import time
import uuid
import json

from src.common.config import env
from src.ingest.sources.ftp_fetcher import ftp_sync
from src.ingest.router import route_input
from src.ingest.rules.project_resolver import resolve_project_id
from src.ingest.rules.department_resolver import resolve_department_ids, dept_terms
from src.ingest.rules.abac_resolver import resolve_abac_attrs, abac_terms
from src.ingest.extractors.signals import extract_signals, signals_to_refs
from src.ingest.chunking.structured_chunker import structured_chunks
from src.ingest.classifiers.security_level import classify_security_level
from src.ingest.classifiers.taxonomy import classify_taxonomy
from src.security.masking import mask_text
from src.storage.object_store import put_object, pick_bucket
from src.pipeline.queue_store import RedisOutbox, OutboxEvent
from src.ingest.dedup import seen_recently


def _uniq_keep(xs: list[str]) -> list[str]:
    out: list[str] = []
    seen = set()
    for x in xs or []:
        s = str(x or "").strip()
        if not s:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def ingest_once():
    tenant_id = env("TENANT_ID")
    staging = env("NAS_STAGING_DIR", "runtime/staging")
    os.makedirs(staging, exist_ok=True)

    outbox = RedisOutbox()
    downloaded = ftp_sync()

    work_dir = os.path.join(staging, "_work")
    os.makedirs(work_dir, exist_ok=True)

    results = []
    for fpath in downloaded:
        parsed_docs = route_input(fpath, work_dir, depth=0)

        for pd in parsed_docs:
            doc_id = f"DOC-{uuid.uuid4().hex[:12]}"
            now = time.strftime("%Y-%m-%d")

            project_id = pd.get("project_id") or resolve_project_id(
                pd.get("source_path", ""),
                pd.get("filename", ""),
                pd.get("tika_meta", {})
            )

            # Department-based ACL (preferred)
            dept_ids = pd.get("dept_ids") or pd.get("departments") or pd.get("department")
            if isinstance(dept_ids, str):
                dept_ids = [x.strip() for x in dept_ids.split(",") if x.strip()]
            if not isinstance(dept_ids, list):
                dept_ids = resolve_department_ids(
                    pd.get("source_path", ""),
                    pd.get("filename", ""),
                    pd.get("tika_meta", {})
                )
            dept_acl = dept_terms([str(x) for x in (dept_ids or []) if str(x).strip()])
            if not dept_acl:
                dept_acl = dept_terms([env("DEFAULT_DEPARTMENT_ID", "ALL")])

            # ABAC attributes (site/trade/vendor/contract) encoded into ACL terms
            meta = dict(pd.get("tika_meta", {}) or {})
            for k in [
                "sites","site","site_id","site_ids",
                "trades","trade","trade_id","trade_ids",
                "vendors","vendor","vendor_id","vendor_ids",
                "contracts","contract","contract_id","contract_ids",
            ]:
                if k in pd and pd.get(k) is not None:
                    meta[k] = pd.get(k)
            abac_attrs = resolve_abac_attrs(pd.get("source_path", ""), pd.get("filename", ""), meta)
            abac_acl = abac_terms(abac_attrs)
            body_raw = pd.get("body", "") or ""
            body = mask_text(body_raw)

            doc = {
                "doc_id": doc_id,
                "tenant_id": tenant_id,
                "project_id": project_id,
                "doc_type": "unknown",
                "taxonomy": "unknown",
                "title": pd.get("filename", ""),
                "security_level": "low",
                # ACL is an allow-list of terms.
                # Department-based visibility is encoded as terms like `dept:SAFETY`.
                # You can add extra terms upstream (e.g., group/site/user) by setting pd['acl'].
                "acl": _uniq_keep([*(pd.get("acl") or []), *dept_acl, *abac_acl]),
                "source_system": "FTP",
                "source_uri": pd.get("source_path", ""),
                "created_at": now,
                "updated_at": now,
                "tags": [],
                "refs": {},
                "signals": [],
                "summary": "",
                "body": body,
                "extract_meta": {
                    "mime": pd.get("mime", ""),
                    "dp_used": bool(pd.get("dp_used", False)),
                    "parse_status": pd.get("parse_status", "ok"),
                    "extract_decision": pd.get("extract_decision", {}),
                },
            }

            # signals + refs
            sig = extract_signals(body)
            doc["signals"] = sig
            doc["refs"] = {**doc.get("refs", {}), **signals_to_refs(sig)}

            # structured pre_chunks if dp used (markdown)
            if doc["extract_meta"]["dp_used"]:
                pcs = structured_chunks(doc["body"])
                doc["pre_chunks"] = [{"section": c.section, "start": c.start, "end": c.end, "text": c.text} for c in pcs]

            # classify
            sec = classify_security_level(doc)
            doc["security_level"] = sec["security_level"]
            doc["security_confidence"] = sec["confidence"]

            tax = classify_taxonomy(doc)
            doc["taxonomy"] = tax["taxonomy"]
            doc["doc_type"] = tax["doc_type"]
            doc["taxonomy_confidence"] = tax["confidence"]

            # Optional de-dup (Redis TTL)
            dup, dkey = seen_recently(tenant_id, project_id, doc)
            if dup:
                results.append({
                    "doc_id": doc_id,
                    "project_id": project_id,
                    "skipped": True,
                    "skip_reason": "dedup_hit",
                    "dedup_key": dkey,
                })
                continue

            # store original/extracted into security bucket
            bucket = pick_bucket(doc["security_level"])
            obj_key = f"{tenant_id}/{project_id}/{doc_id}"

            # store original first (traceability) then extracted json (small)
            try:
                with open(pd["source_path"], "rb") as rb:
                    original_uri = put_object(
                        bucket,
                        obj_key + "/original.bin",
                        rb.read(),
                        content_type=pd.get("mime") or "application/octet-stream",
                        metadata={"doc_id": doc_id, "project_id": project_id},
                    )
            except Exception:
                original_uri = None

            doc["original_uri"] = original_uri

            extracted_uri = put_object(
                bucket,
                obj_key + "/extracted.json",
                json.dumps(doc, ensure_ascii=False).encode("utf-8"),
                content_type="application/json; charset=utf-8",
                metadata={"doc_id": doc_id, "project_id": project_id},
            )

            # enqueue outbox (payload pointer)
            ev = OutboxEvent(
                event_id=str(uuid.uuid4()),
                tenant_id=tenant_id,
                project_id=project_id,
                entity_type="document",
                entity_id=doc_id,
                op="upsert",
                created_at=int(time.time()),
                attempt=0,
                payload_uri=extracted_uri,
                payload={
                    "doc_id": doc_id,
                    "project_id": project_id,
                    "security_level": doc["security_level"],
                    "taxonomy": doc["taxonomy"],
                    "doc_type": doc["doc_type"],
                },
            )
            outbox.enqueue(ev)

            results.append({
                "doc_id": doc_id,
                "project_id": project_id,
                "bucket": bucket,
                "original_uri": original_uri,
                "extracted_uri": extracted_uri,
                "dp_used": doc["extract_meta"]["dp_used"],
                "security_level": doc["security_level"],
                "taxonomy": doc["taxonomy"],
                "skipped": False,
            })

    return results
