from __future__ import annotations

import json
import os
import socket
import time
from dataclasses import dataclass
from typing import Optional, Tuple, Dict, Any, List

from src.common.config import env, env_bool

try:
    import redis  # type: ignore
except Exception as e:
    redis = None  # noqa


@dataclass
class OutboxEvent:
    event_id: str
    tenant_id: str
    project_id: str
    entity_type: str
    entity_id: str
    op: str
    created_at: int
    attempt: int = 0
    payload_uri: Optional[str] = None
    payload: Optional[dict] = None
    last_error: Optional[str] = None


class RedisOutbox:
    """Redis Streams based outbox queue.

    - Scales horizontally via consumer groups.
    - Avoids SQLite for high-user/high-throughput environments.
    - Stores **payload pointer** (payload_uri) by default to keep stream small.
    """

    def __init__(self):
        if redis is None:
            raise RuntimeError("redis library not installed; cannot use RedisOutbox")

        self.url = env("REDIS_URL", "redis://localhost:6379/0")
        self.stream = env("OUTBOX_STREAM", "outbox")
        self.dead_stream = env("OUTBOX_DEAD_STREAM", "outbox_dead")
        self.group = env("OUTBOX_GROUP", "outbox_cg")
        self.maxlen = int(env("OUTBOX_STREAM_MAXLEN", "200000"))
        self.max_attempts = int(env("OUTBOX_MAX_ATTEMPTS", "5"))
        self.enabled = env_bool("OUTBOX_ENABLED", "true")

        self.r = redis.from_url(self.url)
        self._ensure_group()

    def _ensure_group(self):
        # Create consumer group if missing.
        try:
            self.r.xgroup_create(name=self.stream, groupname=self.group, id="0", mkstream=True)
        except Exception as e:
            msg = str(e).lower()
            if "busygroup" in msg or "consumer group name already exists" in msg:
                return
            # Redis < 5 may raise ResponseError
            if "exists" in msg:
                return
            raise

    @staticmethod
    def default_consumer() -> str:
        return os.getenv("OUTBOX_CONSUMER") or socket.gethostname()

    def enqueue(self, ev: OutboxEvent) -> str:
        if not self.enabled:
            return "disabled"

        fields: Dict[str, Any] = {
            "event_id": ev.event_id,
            "tenant_id": ev.tenant_id,
            "project_id": ev.project_id,
            "entity_type": ev.entity_type,
            "entity_id": ev.entity_id,
            "op": ev.op,
            "created_at": str(ev.created_at),
            "attempt": str(ev.attempt),
        }
        if ev.payload_uri:
            fields["payload_uri"] = ev.payload_uri
        if ev.payload is not None:
            # avoid huge payload in stream; keep optional
            fields["payload_json"] = json.dumps(ev.payload, ensure_ascii=False)
        if ev.last_error:
            fields["last_error"] = ev.last_error[:1000]

        # Trim stream approximately to cap memory usage.
        return self.r.xadd(self.stream, fields, maxlen=self.maxlen, approximate=True)

    def read_one(self, consumer: Optional[str] = None, block_ms: int = 1000) -> Optional[Tuple[str, OutboxEvent]]:
        if not self.enabled:
            time.sleep(block_ms / 1000.0)
            return None

        consumer = consumer or self.default_consumer()
        resp = self.r.xreadgroup(
            groupname=self.group,
            consumername=consumer,
            streams={self.stream: ">"},
            count=1,
            block=block_ms
        )
        if not resp:
            return None

        # resp: [(stream, [(id, {field: value})])]
        _stream, items = resp[0]
        sid, fields = items[0]
        ev = self._parse(fields)
        return sid, ev

    def ack(self, stream_id: str):
        if not self.enabled:
            return
        self.r.xack(self.stream, self.group, stream_id)

    def dead_letter(self, ev: OutboxEvent, reason: str):
        if not self.enabled:
            return
        fields = {
            "event_id": ev.event_id,
            "tenant_id": ev.tenant_id,
            "project_id": ev.project_id,
            "entity_type": ev.entity_type,
            "entity_id": ev.entity_id,
            "op": ev.op,
            "created_at": str(ev.created_at),
            "attempt": str(ev.attempt),
            "reason": (reason or "")[:2000],
        }
        if ev.payload_uri:
            fields["payload_uri"] = ev.payload_uri
        self.r.xadd(self.dead_stream, fields, maxlen=100000, approximate=True)

    def retry_or_dead(self, stream_id: str, ev: OutboxEvent, error: str):
        ev.attempt = int(ev.attempt or 0) + 1
        ev.last_error = (error or "")[:1000]
        if ev.attempt >= self.max_attempts:
            self.dead_letter(ev, f"max_attempts_reached: {error}")
            self.ack(stream_id)
            return "DEAD"
        # Re-enqueue and ack old stream id (avoid pending build-up).
        self.enqueue(ev)
        self.ack(stream_id)
        return "RETRY"

    def _parse(self, fields: dict) -> OutboxEvent:
        def _get(k):
            v = fields.get(k)
            if isinstance(v, bytes):
                return v.decode("utf-8", errors="ignore")
            return v

        payload_json = _get("payload_json")
        payload = None
        if payload_json:
            try:
                payload = json.loads(payload_json)
            except Exception:
                payload = None

        return OutboxEvent(
            event_id=str(_get("event_id") or ""),
            tenant_id=str(_get("tenant_id") or ""),
            project_id=str(_get("project_id") or ""),
            entity_type=str(_get("entity_type") or ""),
            entity_id=str(_get("entity_id") or ""),
            op=str(_get("op") or ""),
            created_at=int(_get("created_at") or 0),
            attempt=int(_get("attempt") or 0),
            payload_uri=_get("payload_uri"),
            payload=payload,
            last_error=_get("last_error"),
        )
