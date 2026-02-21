from __future__ import annotations

import hashlib
from typing import Tuple

from src.common.config import env, env_bool

try:
    import redis  # type: ignore
except Exception:
    redis = None


def _hash_doc(doc: dict, max_chars: int) -> str:
    title = (doc.get("title") or "")[:200]
    dtype = (doc.get("doc_type") or "")[:50]
    body = (doc.get("body") or "")[:max_chars]
    raw = (dtype + "\n" + title + "\n" + body).encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()


def seen_recently(tenant_id: str, project_id: str, doc: dict) -> Tuple[bool, str | None]:
    """Redis TTL based de-duplication.

    Returns (is_duplicate, key_used)
    """
    if not env_bool("DEDUP_ENABLED", "false"):
        return False, None
    if redis is None:
        return False, None

    ttl = int(env("DEDUP_KEY_TTL_SEC", str(int(env("DEDUP_WINDOW_DAYS","7")) * 86400)))
    max_chars = int(env("DEDUP_HASH_MAX_CHARS", "200000"))
    h = _hash_doc(doc, max_chars=max_chars)
    key = f"dedup:{tenant_id}:{project_id}:{h}"

    try:
        r = redis.from_url(env("REDIS_URL"))
        ok = r.set(key, "1", nx=True, ex=ttl)
        if ok:
            return False, key
        return True, key
    except Exception:
        # fail-open
        return False, key
