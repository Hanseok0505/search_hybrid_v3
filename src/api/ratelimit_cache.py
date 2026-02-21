import json, hashlib, os
from src.common.config import env, env_bool
try:
    import redis
except Exception:
    redis = None

class Cache:
    def __init__(self):
        self.enabled = env_bool("CACHE_ENABLED","true") and (redis is not None)
        self.r = redis.from_url(env("REDIS_URL")) if self.enabled else None
        self.default_ttl = int(os.getenv("CACHE_TTL_DEFAULT","60"))

    def _k(self, prefix: str, payload: dict):
        raw = json.dumps(payload, sort_keys=True).encode()
        return f"{prefix}:{hashlib.sha256(raw).hexdigest()}"

    def get(self, prefix: str, payload: dict):
        if not self.enabled:
            return None
        v = self.r.get(self._k(prefix,payload))
        return json.loads(v) if v else None

    def set(self, prefix: str, payload: dict, value: dict, ttl: int | None = None):
        if not self.enabled:
            return
        if ttl is None:
            ttl = int(os.getenv(f"CACHE_TTL_{prefix.upper()}", str(self.default_ttl)))
        self.r.setex(self._k(prefix,payload), ttl, json.dumps(value, ensure_ascii=False))

cache = Cache()



def enforce_rate_limit(key: str):
    """Fixed-window rate limiter using Redis.

    - key is expected to include tenant:user:path, but any string is accepted.
    - If disabled or Redis unavailable, it is a no-op.
    - Fail-open when Redis errors (availability first), but do not swallow HTTPException.
    """
    enabled = env_bool("RATE_LIMIT_ENABLED", "false") and (redis is not None)
    if not enabled:
        return

    from fastapi import HTTPException

    window = int(env("RATE_LIMIT_WINDOW_SEC", "60"))
    # Determine endpoint category by suffix
    path = key.split(":")[-1] if ":" in key else key
    max_search = int(env("RATE_LIMIT_SEARCH_MAX", "120"))
    max_chat = int(env("RATE_LIMIT_CHAT_MAX", "30"))
    max_other = int(env("RATE_LIMIT_OTHER_MAX", "300"))

    if "/chat" in path:
        limit = max_chat
    elif "/search" in path:
        limit = max_search
    else:
        limit = max_other

    k = f"rl:{key}"
    try:
        r = redis.from_url(env("REDIS_URL"))
        n = r.incr(k)
        if n == 1:
            r.expire(k, window)
        if n > limit:
            raise HTTPException(status_code=429, detail="rate_limit_exceeded")
    except HTTPException:
        raise
    except Exception:
        # If Redis is down, fail-open for availability.
        return
