from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, Optional

from src.common.config import env, env_bool

try:
    import redis  # type: ignore
except Exception:
    redis = None


_RX_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RX_PHONE = re.compile(r"\b\d{2,4}[-\s]?\d{3,4}[-\s]?\d{4}\b")
_RX_LONGNUM = re.compile(r"\b\d{5,}\b")


def _mask_query(q: str) -> str:
    s = (q or "").strip()
    if not s:
        return ""
    s = _RX_EMAIL.sub("[email]", s)
    s = _RX_PHONE.sub("[phone]", s)
    # long numeric ids -> keep last 3 digits only
    def _mask_num(m):
        x = m.group(0)
        return "[num]" + x[-3:]
    s = _RX_LONGNUM.sub(_mask_num, s)
    return s[:500]


class QueryLogger:
    """Lightweight, scalable query logging to Redis Streams.

    - No SQLite.
    - Designed for offline mining of abbreviations/synonyms and routing stats.
    """

    def __init__(self):
        self.enabled = env_bool("QUERY_LOG_ENABLED", "false") and redis is not None
        self.url = env("REDIS_URL", "redis://localhost:6379/0")
        self.stream = env("QUERY_LOG_STREAM", "queries")
        self.maxlen = int(os.getenv("QUERY_LOG_STREAM_MAXLEN", "200000"))
        self.sample_rate = float(os.getenv("QUERY_LOG_SAMPLE_RATE", "0.10"))
        self._client = None
        if self.enabled:
            try:
                self._client = redis.from_url(self.url)
            except Exception:
                self._client = None
                self.enabled = False

    def log(
        self,
        *,
        event: str,
        query: str,
        tenant_id: str,
        project_id: str,
        user_id: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not self.enabled or self._client is None:
            return
        # sampling
        try:
            import random

            if self.sample_rate < 1.0 and random.random() > self.sample_rate:
                return
        except Exception:
            pass

        q_mask = _mask_query(query)
        if not q_mask:
            return

        data: Dict[str, str] = {
            "ts": str(int(time.time() * 1000)),
            "event": str(event or "query"),
            "tenant_id": str(tenant_id or ""),
            "project_id": str(project_id or ""),
            "query": q_mask,
        }
        if user_id:
            data["user_id"] = str(user_id)[:80]
        if meta:
            # Keep meta tiny
            for k, v in (meta or {}).items():
                if v is None:
                    continue
                if isinstance(v, (list, tuple)):
                    v = ",".join([str(x) for x in v][:6])
                data[f"m_{k}"] = str(v)[:160]

        try:
            # approximate trimming for speed
            self._client.xadd(self.stream, data, maxlen=self.maxlen, approximate=True)
        except Exception:
            return


query_logger = QueryLogger()
