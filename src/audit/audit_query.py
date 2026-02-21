from __future__ import annotations
import os, json, time, glob
from typing import Any, Dict, List, Optional

from src.common.config import env
from src.indexers.es_setup import es_client

def _try_es_search(tenant_id: str, project_id: str, doc_id: Optional[str], entity_label: Optional[str], entity_key: Optional[str],
                   limit: int, days_back: int) -> Optional[List[Dict[str, Any]]]:
    idx = os.getenv("ES_AUDIT_INDEX","audit_index").strip()
    if not idx:
        return None
    try:
        es = es_client()
        # simple sanity
        if not es.indices.exists(index=idx):
            return None

        # time filter
        now_ms = int(time.time()*1000)
        start_ms = now_ms - int(days_back) * 24*3600*1000

        must = [
            {"term":{"tenant_id": tenant_id}},
            {"term":{"project_id": project_id}},
            {"range":{"ts":{"gte": start_ms, "lte": now_ms}}}
        ]
        # softlink decision endpoints (single + bulk + auto)
        must.append({"terms":{"endpoint": ["/admin/softlinks/decide","/admin/softlinks/decide_bulk","/softlinks/auto_promote"]}})

        if doc_id:
            must.append({"term":{"doc_id": doc_id}})
        if entity_label:
            must.append({"term":{"entity_label": entity_label}})
        if entity_key:
            must.append({"term":{"entity_key": entity_key}})

        r = es.search(index=idx, size=min(limit, 200), query={"bool":{"must": must}}, sort=[{"ts":"desc"}])
        out=[]
        for h in r.get("hits",{}).get("hits",[]):
            src=h.get("_source") or {}
            out.append(src)
        return out[:limit]
    except Exception:
        return None

def _read_worm_files(limit: int, days_back: int) -> List[Dict[str, Any]]:
    base = "runtime/audit"
    out=[]
    # newest days first
    for i in range(days_back):
        day = time.strftime("%Y-%m-%d", time.localtime(time.time() - i*24*3600))
        p = os.path.join(base, day, "audit.jsonl")
        if not os.path.exists(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line=line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        continue
        except Exception:
            continue
    # sort desc by ts if present
    out.sort(key=lambda x: (x.get("ts") or x.get("audit",{}).get("ts") or 0), reverse=True)
    return out[:limit*5]

def query_softlink_audit(tenant_id: str, project_id: str, doc_id: Optional[str]=None, entity_label: Optional[str]=None,
                         entity_key: Optional[str]=None, limit: int=50, days_back: int=7) -> List[Dict[str, Any]]:
    es_res = _try_es_search(tenant_id, project_id, doc_id, entity_label, entity_key, limit=limit, days_back=days_back)
    if es_res is not None:
        return es_res

    # fallback: worm jsonl local
    rows = _read_worm_files(limit=limit, days_back=days_back)

    filtered=[]
    for r in rows:
        # our worm_logger wraps as {"audit": True, ...event...} OR {"audit": True, "audit":True?} but we keep robust
        ev = r
        if isinstance(r, dict) and "audit" in r and isinstance(r.get("audit"), bool) and len(r) > 1:
            ev = {k:v for k,v in r.items() if k != "audit"}

        if ev.get("tenant_id") != tenant_id:
            continue
        if ev.get("project_id") != project_id:
            continue
        if ev.get("endpoint") not in ("/admin/softlinks/decide","/admin/softlinks/decide_bulk","/softlinks/auto_promote"):
            continue
        if doc_id and ev.get("doc_id") != doc_id:
            continue
        if entity_label and ev.get("entity_label") != entity_label:
            continue
        if entity_key and ev.get("entity_key") != entity_key:
            continue
        filtered.append(ev)

    filtered.sort(key=lambda x: x.get("ts",0), reverse=True)
    return filtered[:limit]
