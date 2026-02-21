from __future__ import annotations

"""Small Redis cache helper used across modules.

We intentionally avoid SQLite (scale constraints) and keep this module dependency-light.

Keys
----
We use a stable SHA256 hash of a JSON payload.
Prefix-based TTL is supported via env vars like CACHE_TTL_PLAN.
"""

import hashlib
import json
import os
from typing import Any, Optional

from src.common.config import env, env_bool

try:
    import redis  # type: ignore
except Exception:
    redis = None


class RedisCache:
    def __init__(self):
        self.enabled = env_bool("CACHE_ENABLED", "true") and (redis is not None)
        self.url = env("REDIS_URL", "redis://localhost:6379/0")
        self.default_ttl = int(os.getenv("CACHE_TTL_DEFAULT", "60"))
        self._client = None
        if self.enabled:
            try:
                self._client = redis.from_url(self.url)
            except Exception:
                self._client = None
                self.enabled = False

    def _k(self, prefix: str, payload: Any) -> str:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return f"{prefix}:{hashlib.sha256(raw).hexdigest()}"

    def get(self, prefix: str, payload: Any) -> Optional[Any]:
        if not self.enabled or self._client is None:
            return None
        try:
            v = self._client.get(self._k(prefix, payload))
            if not v:
                return None
            return json.loads(v)
        except Exception:
            return None

    def set(self, prefix: str, payload: Any, value: Any, ttl: int | None = None) -> None:
        if not self.enabled or self._client is None:
            return
        if ttl is None:
            ttl = int(os.getenv(f"CACHE_TTL_{prefix.upper()}", str(self.default_ttl)))
        try:
            self._client.setex(self._k(prefix, payload), ttl, json.dumps(value, ensure_ascii=False))
        except Exception:
            return


cache = RedisCache()
