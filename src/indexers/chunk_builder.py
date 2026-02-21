from __future__ import annotations
from typing import List, Dict, Any

from src.common.config import env
from src.common.ids import make_chunk_id
from src.ingest.chunking.strategy import build_spans

def build_chunk_docs(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build ES/Milvus/Graph index chunk documents from an ingested doc dict.

    - Uses doc_type-aware chunking strategy.
    - Preserves chunk_offset_start/end for UI evidence highlighting.
    """
    tenant_id = doc.get("tenant_id") or env("TENANT_ID")
    project_ids = doc.get("project_ids") or []
    project_id = doc.get("project_id") or (project_ids[0] if project_ids else env("DEFAULT_PROJECT_ID", "GLOBAL"))
    body = doc.get("body","") or ""
    doc_type = doc.get("doc_type") or "unknown"
    dp_used = bool(doc.get("extract_meta", {}).get("dp_used")) if isinstance(doc.get("extract_meta"), dict) else bool(doc.get("dp_used"))

    spans = []
    # prefer pre_chunks if present (e.g., DP markdown structured chunker already ran upstream)
    if doc.get("pre_chunks"):
        for pc in doc["pre_chunks"]:
            spans.append({
                "section": pc.get("section") or "body",
                "start": int(pc["start"]),
                "end": int(pc["end"]),
                "text": pc.get("text","") or ""
            })
    else:
        spans = [s.__dict__ for s in build_spans(body, doc_type=doc_type, dp_used=dp_used)]

    out=[]
    for sp in spans:
        s = int(sp["start"]); e = int(sp["end"])
        out.append({
            "tenant_id": tenant_id,
            "project_id": project_id,
            "project_ids": project_ids or None,
            "security_level": doc["security_level"],
            "acl": doc["acl"],
            "doc_type": doc_type,
            "doc_id": doc["doc_id"],
            "chunk_id": make_chunk_id(doc["doc_id"], s, e),
            "section": sp.get("section","") or "body",
            "chunk_offset_start": s,
            "chunk_offset_end": e,
            "title": doc.get("title",""),
            "chunk_text": (sp.get("text","") or "").strip(),
            "tags": doc.get("tags", []),
            "signals": doc.get("signals", []),
            "created_at": doc["created_at"],
            "updated_at": doc["updated_at"],
        })
    return out
