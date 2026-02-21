from fastapi import APIRouter, Header, HTTPException
from typing import Optional

from src.api.auth import decode_token
from src.common.config import env, env_bool

router = APIRouter(prefix="/admin", tags=["admin"])

def _is_admin(roles):
    roles = roles or []
    return ("admin" in roles) or ("pm" in roles)

def _safe_env(keys: list[str]) -> dict:
    out={}
    for k in keys:
        v = env(k, "")
        if not v:
            continue
        # do not leak secrets
        if any(s in k.upper() for s in ["KEY","PASS","SECRET","TOKEN"]):
            out[k] = "***"
        else:
            out[k] = v
    return out

@router.get("/config")
def get_config(authorization: Optional[str]=Header(default=None)):
    claims = decode_token(authorization)
    if claims and not _is_admin(claims.get("roles", [])):
        raise HTTPException(403, "Admin role required")

    flags = {
        "CACHE_ENABLED": env_bool("CACHE_ENABLED","true"),
        "OUTBOX_ENABLED": env_bool("OUTBOX_ENABLED","true"),
        "RATE_LIMIT_ENABLED": env_bool("RATE_LIMIT_ENABLED","false"),
        "QUERY_EXPANSION_ENABLED": env_bool("QUERY_EXPANSION_ENABLED","true"),
        "DEDUP_ENABLED": env_bool("DEDUP_ENABLED","false"),
        "RERANK_ENABLED": env_bool("RERANK_ENABLED","false"),
        "SOFTLINK_SLA_ENABLED": env_bool("SOFTLINK_SLA_ENABLED","true"),
    }

    refs = _safe_env([
        "ES_URL","ES_DOC_INDEX","ES_CHUNK_INDEX","ES_ENTITY_INDEX","ES_AUDIT_INDEX",
        "MILVUS_HOST","MILVUS_PORT","MILVUS_COLLECTION",
        "NEO4J_URI","REDIS_URL",
        "TIKA_SERVER_URL","UPSTAGE_DP_URL","UPSTAGE_DP_OUTPUT",
        "OUTBOX_STREAM","OUTBOX_GROUP","OUTBOX_STREAM_MAXLEN","OUTBOX_MAX_ATTEMPTS",
        "QUERY_EXPANSION_PATH",
        "TERM_CATALOG_PATH",
        "INTENT_BOOST_CONFIG",
    ])

    return {"flags": flags, "config": refs}
