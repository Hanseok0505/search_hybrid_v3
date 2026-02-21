from __future__ import annotations

import time
from typing import Dict, Any

from neo4j import GraphDatabase

from src.common.config import env
from src.softlink.policy import sla_enabled, sla_due_soon_hours, sla_auto_expire_enabled, sla_grace_hours


def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))


def tick_sla(tenant_id: str, project_id: str) -> Dict[str, Any]:
    """Update SLA state for proposed softlinks.

    - on_time: now <= due_at - due_soon
    - due_soon: due_soon window
    - overdue: now > due_at
    - (optional) auto-expire: now > due_at + grace_hours
    """
    if not sla_enabled(project_id=project_id):
        return {"enabled": False, "updated": 0, "expired": 0}

    now = int(time.time())
    due_soon_sec = int(sla_due_soon_hours(project_id=project_id)) * 3600
    grace_sec = int(sla_grace_hours(project_id=project_id)) * 3600

    drv = _drv()
    updated = 0
    expired = 0
    with drv.session() as s:
        # Update SLA state for all proposed links with due_at
        q1 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status='proposed' AND r.due_at IS NOT NULL
        WITH r,
             CASE
               WHEN $now > r.due_at THEN 'overdue'
               WHEN $now + $due_soon_sec >= r.due_at THEN 'due_soon'
               ELSE 'on_time'
             END AS st
        WHERE coalesce(r.sla_state,'') <> st
        SET r.sla_state = st,
            r.sla_updated_at = $now
        RETURN count(r) AS n
        """
        updated = int(s.run(q1, tid=tenant_id, pid=project_id, now=now, due_soon_sec=due_soon_sec).single()["n"])

        if sla_auto_expire_enabled(project_id=project_id):
            q2 = """
            MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
            WHERE r.status='proposed' AND r.due_at IS NOT NULL AND $now > (r.due_at + $grace_sec)
            SET r.status='expired',
                r.sla_state='overdue',
                r.expired_at=$now
            RETURN count(r) AS n
            """
            expired = int(s.run(q2, tid=tenant_id, pid=project_id, now=now, grace_sec=grace_sec).single()["n"])

    drv.close()
    return {"enabled": True, "updated": updated, "expired": expired, "ts": now}
