from neo4j import GraphDatabase
from src.common.config import env
import time
from src.softlink.policy import max_review_comment_chars

def _drv():
    return GraphDatabase.driver(env("NEO4J_URI"), auth=(env("NEO4J_USER"), env("NEO4J_PASS")))

def list_softlinks(
    tenant_id: str,
    project_id: str,
    status: str = "proposed",
    limit: int = 50,
    offset: int = 0,
    assignee: str | None = None,
    unassigned_only: bool = False,
    sla_state: str | None = None,
):
    q = """
    MATCH (d:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->(e)
    WHERE r.status = $status
      AND ($assignee IS NULL OR r.assigned_to = $assignee)
      AND ($unassigned_only = false OR r.assigned_to IS NULL OR r.assigned_to = '')
      AND ($sla_state IS NULL OR r.sla_state = $sla_state)
    RETURN d.doc_id as doc_id,
           labels(e)[0] as entity_label,
           r.key as entity_key,
           r.confidence as confidence,
           r.why as why,
           r.evidence_span as evidence_span,
           r.evidence_start as evidence_start,
           r.evidence_end as evidence_end,
           r.evidence_spans as evidence_spans,
           r.evidence_starts as evidence_starts,
           r.evidence_ends as evidence_ends,
           r.model as model,
           r.created_at as created_at,
           r.updated_at as updated_at,
           r.due_at as due_at,
           r.sla_state as sla_state,
           r.assigned_to as assigned_to,
           r.assigned_at as assigned_at,
           r.assigned_by as assigned_by,
           r.reviewed_at as reviewed_at,
           r.reviewed_by as reviewed_by,
           r.review_comment as review_comment
    ORDER BY coalesce(r.due_at, 9223372036854775807) ASC, r.confidence DESC, r.created_at DESC
    SKIP $offset LIMIT $limit
    """
    drv = _drv()
    rows = []
    with drv.session() as s:
        for r in s.run(
            q,
            tid=tenant_id,
            pid=project_id,
            status=status,
            limit=limit,
            offset=offset,
            assignee=assignee,
            unassigned_only=unassigned_only,
            sla_state=sla_state,
        ):
            rows.append(dict(r))
    drv.close()
    return rows


def assign_softlink(
    tenant_id: str,
    project_id: str,
    doc_id: str,
    entity_label: str,
    entity_key: str,
    assignee: str | None,
    assigned_by: str,
):
    """Assign or unassign a softlink. If assignee is None/empty -> unassign."""
    assignee = (assignee or "").strip() or None
    q = f"""
    MATCH (d:Document {{tenant_id:$tid, project_id:$pid, doc_id:$doc}})
    MATCH (d)-[r:SUGGESTS_LINK]->(e:{entity_label} {{tenant_id:$tid}})
    WHERE r.key = $ekey AND r.status='proposed'
    SET r.assigned_to=$assignee,
        r.assigned_at=CASE WHEN $assignee IS NULL THEN NULL ELSE $ts END,
        r.assigned_by=CASE WHEN $assignee IS NULL THEN NULL ELSE $assigned_by END
    RETURN r.assigned_to as assigned_to
    """
    drv = _drv()
    with drv.session() as s:
        res = s.run(
            q,
            tid=tenant_id,
            pid=project_id,
            doc=doc_id,
            ekey=entity_key,
            assignee=assignee,
            assigned_by=assigned_by,
            ts=int(time.time()),
        ).single()
    drv.close()
    return res["assigned_to"] if res else None


def claim_next_softlink(
    tenant_id: str,
    project_id: str,
    reviewer: str,
    label_filter: str | None = None,
):
    """Atomically claim one unassigned proposed softlink for a reviewer."""
    q = """
    MATCH (d:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->(e)
    WHERE r.status='proposed'
      AND (r.assigned_to IS NULL OR r.assigned_to='')
      AND ($label IS NULL OR r.label = $label)
    WITH d, r, e
    ORDER BY coalesce(r.due_at, 9223372036854775807) ASC, r.confidence DESC, r.created_at ASC
    LIMIT 1
    SET r.assigned_to=$reviewer,
        r.assigned_at=$ts,
        r.assigned_by='system'
    RETURN d.doc_id as doc_id,
           labels(e)[0] as entity_label,
           r.key as entity_key,
           r.confidence as confidence,
           r.why as why,
           r.evidence_span as evidence_span,
           r.evidence_start as evidence_start,
           r.evidence_end as evidence_end,
           r.evidence_spans as evidence_spans,
           r.evidence_starts as evidence_starts,
           r.evidence_ends as evidence_ends,
           r.model as model,
           r.created_at as created_at,
           r.due_at as due_at,
           r.sla_state as sla_state,
           r.assigned_to as assigned_to,
           r.assigned_at as assigned_at,
           r.reviewed_at as reviewed_at,
           r.reviewed_by as reviewed_by,
           r.review_comment as review_comment
    """
    drv = _drv()
    row = None
    with drv.session() as s:
        res = s.run(q, tid=tenant_id, pid=project_id, reviewer=reviewer, ts=int(time.time()), label=label_filter).single()
        row = dict(res) if res else None
    drv.close()
    return row

def _clean_comment(comment: str | None) -> str | None:
    if not comment:
        return None
    c = str(comment).strip()
    if not c:
        return None
    # hard limit for DB + audit safety
    maxc = max_review_comment_chars()
    return c[:maxc]

def set_status(
    tenant_id: str,
    project_id: str,
    doc_id: str,
    entity_label: str,
    entity_key: str,
    status: str,
    reviewer: str,
    comment: str | None = None
):
    q = f"""
    MATCH (d:Document {{tenant_id:$tid, project_id:$pid, doc_id:$doc}})
    MATCH (d)-[r:SUGGESTS_LINK]->(e:{entity_label} {{tenant_id:$tid}})
    WHERE r.key = $ekey
    SET r.status=$status,
        r.reviewed_at=$ts,
        r.reviewed_by=$reviewer,
        r.review_comment=coalesce($comment, r.review_comment)
    RETURN r.status as status
    """
    drv = _drv()
    with drv.session() as s:
        res = s.run(
            q,
            tid=tenant_id, pid=project_id, doc=doc_id, ekey=entity_key,
            status=status, ts=int(time.time()), reviewer=reviewer,
            comment=_clean_comment(comment)
        ).single()
    drv.close()
    return res["status"] if res else None

def promote_to_hardlink(
    tenant_id: str,
    project_id: str,
    doc_id: str,
    entity_label: str,
    entity_key: str,
    reviewer: str,
    comment: str | None = None
):
    q = f"""
    MATCH (d:Document {{tenant_id:$tid, project_id:$pid, doc_id:$doc}})
    MATCH (d)-[r:SUGGESTS_LINK]->(e:{entity_label} {{tenant_id:$tid}})
    WHERE r.key = $ekey
    MERGE (d)-[:RELATES_TO]->(e)
    SET r.status='approved',
        r.reviewed_at=$ts,
        r.reviewed_by=$reviewer,
        r.review_comment=coalesce($comment, r.review_comment)
    RETURN 'approved' as status
    """
    drv = _drv()
    with drv.session() as s:
        res = s.run(
            q,
            tid=tenant_id, pid=project_id, doc=doc_id, ekey=entity_key,
            ts=int(time.time()), reviewer=reviewer,
            comment=_clean_comment(comment)
        ).single()
    drv.close()
    return res["status"] if res else None

def expire_old(tenant_id: str, project_id: str, ttl_seconds: int = 7 * 24 * 3600):
    now = int(time.time())
    cutoff = now - ttl_seconds
    q = """
    MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
    WHERE r.status='proposed' AND r.created_at < $cutoff
    SET r.status='expired'
    RETURN count(r) as n
    """
    drv = _drv()
    with drv.session() as s:
        n = s.run(q, tid=tenant_id, pid=project_id, cutoff=cutoff).single()["n"]
    drv.close()
    return n


def softlink_stats(tenant_id: str, project_id: str) -> dict:
    """Quick stats for ops dashboard: counts by status/assignee/SLA."""
    out = {
        "by_status": {},
        "proposed": {
            "by_sla_state": {},
            "by_assignee": {},
            "unassigned": 0,
            "overdue": 0,
            "total": 0,
        },
    }

    drv = _drv()
    with drv.session() as s:
        # by status
        q1 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        RETURN r.status as status, count(r) as n
        """
        for rec in s.run(q1, tid=tenant_id, pid=project_id):
            st = (rec.get("status") or "").strip() or "(null)"
            out["by_status"][st] = int(rec.get("n") or 0)

        # proposed totals by sla_state
        q2 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status='proposed'
        RETURN r.sla_state as sla_state, count(r) as n
        """
        tot = 0
        for rec in s.run(q2, tid=tenant_id, pid=project_id):
            st = (rec.get("sla_state") or "").strip() or "(unset)"
            n = int(rec.get("n") or 0)
            out["proposed"]["by_sla_state"][st] = n
            tot += n
        out["proposed"]["total"] = tot

        # by assignee (top 50)
        q3 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status='proposed'
        RETURN r.assigned_to as assigned_to, count(r) as n
        ORDER BY n DESC
        LIMIT 50
        """
        for rec in s.run(q3, tid=tenant_id, pid=project_id):
            a = (rec.get("assigned_to") or "").strip() or "(unassigned)"
            out["proposed"]["by_assignee"][a] = int(rec.get("n") or 0)

        # unassigned count
        q4 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status='proposed' AND (r.assigned_to IS NULL OR r.assigned_to='')
        RETURN count(r) as n
        """
        out["proposed"]["unassigned"] = int(s.run(q4, tid=tenant_id, pid=project_id).single()["n"])

        # overdue count
        q5 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status='proposed' AND r.sla_state='overdue'
        RETURN count(r) as n
        """
        out["proposed"]["overdue"] = int(s.run(q5, tid=tenant_id, pid=project_id).single()["n"])

    drv.close()
    return out


def softlink_metrics(tenant_id: str, project_id: str, days_back: int = 14) -> dict:
    """Detailed metrics for reviewer dashboard.

    - reviewed_per_day: counts of approved/rejected/expired per day
    - lead_time_sec: avg/p50/p90 time from created_at -> reviewed_at
    - sla: on-time ratio (reviewed_at <= due_at)
    - reviewer_leaderboard: reviewed counts + avg lead time per reviewer
    """
    days_back = max(1, min(int(days_back or 14), 90))
    now = int(time.time())
    start = now - days_back * 24 * 3600

    out = {
        "window_days": days_back,
        "ts": now,
        "reviewed_per_day": [],  # list[{day, approved, rejected, expired, total}]
        "lead_time_sec": {"avg": None, "p50": None, "p90": None},
        "sla": {"total_reviewed": 0, "on_time": 0, "on_time_ratio": None},
        "reviewer_leaderboard": [],  # list[{reviewer, reviewed_total, approved, rejected, expired, avg_lead_time_sec}]
        "by_label_reviewed": {},
    }

    drv = _drv()
    with drv.session() as s:
        # reviewed per day
        q1 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status IN ['approved','rejected','expired']
          AND r.reviewed_at IS NOT NULL
          AND r.reviewed_at >= $start
        WITH date(datetime({epochSeconds: r.reviewed_at})) AS day, r.status AS st, count(r) AS n
        RETURN toString(day) AS day, st, n
        ORDER BY day ASC
        """
        by_day = {}
        for rec in s.run(q1, tid=tenant_id, pid=project_id, start=start):
            d = rec.get("day")
            st = rec.get("st")
            n = int(rec.get("n") or 0)
            by_day.setdefault(d, {"day": d, "approved": 0, "rejected": 0, "expired": 0, "total": 0})
            if st in ("approved","rejected","expired"):
                by_day[d][st] += n
                by_day[d]["total"] += n

        out["reviewed_per_day"] = [by_day[k] for k in sorted(by_day.keys())]

        # lead time stats
        q2 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status IN ['approved','rejected','expired']
          AND r.reviewed_at IS NOT NULL
          AND r.created_at IS NOT NULL
          AND r.reviewed_at >= $start
        WITH (r.reviewed_at - r.created_at) AS lead
        RETURN avg(lead) AS avg,
               percentileCont(lead, 0.5) AS p50,
               percentileCont(lead, 0.9) AS p90
        """
        rec = s.run(q2, tid=tenant_id, pid=project_id, start=start).single()
        if rec:
            out["lead_time_sec"] = {
                "avg": float(rec.get("avg")) if rec.get("avg") is not None else None,
                "p50": float(rec.get("p50")) if rec.get("p50") is not None else None,
                "p90": float(rec.get("p90")) if rec.get("p90") is not None else None,
            }

        # SLA on-time ratio
        q3 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status IN ['approved','rejected','expired']
          AND r.reviewed_at IS NOT NULL
          AND r.reviewed_at >= $start
        WITH count(r) AS total,
             sum(CASE WHEN r.due_at IS NOT NULL AND r.reviewed_at <= r.due_at THEN 1 ELSE 0 END) AS on_time
        RETURN total, on_time
        """
        rec = s.run(q3, tid=tenant_id, pid=project_id, start=start).single()
        if rec:
            total = int(rec.get("total") or 0)
            on_time = int(rec.get("on_time") or 0)
            out["sla"]["total_reviewed"] = total
            out["sla"]["on_time"] = on_time
            out["sla"]["on_time_ratio"] = (on_time / total) if total else None

        # reviewer leaderboard
        q4 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status IN ['approved','rejected','expired']
          AND r.reviewed_by IS NOT NULL
          AND r.reviewed_at IS NOT NULL
          AND r.reviewed_at >= $start
        WITH r.reviewed_by AS reviewer,
             r.status AS st,
             (CASE WHEN r.created_at IS NOT NULL THEN (r.reviewed_at - r.created_at) ELSE NULL END) AS lead
        WITH reviewer,
             sum(CASE WHEN st='approved' THEN 1 ELSE 0 END) AS approved,
             sum(CASE WHEN st='rejected' THEN 1 ELSE 0 END) AS rejected,
             sum(CASE WHEN st='expired' THEN 1 ELSE 0 END) AS expired,
             avg(lead) AS avg_lead
        RETURN reviewer, approved, rejected, expired, (approved+rejected+expired) AS total, avg_lead
        ORDER BY total DESC
        LIMIT 50
        """
        lb=[]
        for rec in s.run(q4, tid=tenant_id, pid=project_id, start=start):
            lb.append({
                "reviewer": rec.get("reviewer"),
                "reviewed_total": int(rec.get("total") or 0),
                "approved": int(rec.get("approved") or 0),
                "rejected": int(rec.get("rejected") or 0),
                "expired": int(rec.get("expired") or 0),
                "avg_lead_time_sec": float(rec.get("avg_lead")) if rec.get("avg_lead") is not None else None,
            })
        out["reviewer_leaderboard"] = lb

        # by label reviewed (top 50)
        q5 = """
        MATCH (:Document {tenant_id:$tid, project_id:$pid})-[r:SUGGESTS_LINK]->()
        WHERE r.status IN ['approved','rejected','expired']
          AND r.reviewed_at IS NOT NULL
          AND r.reviewed_at >= $start
        RETURN r.label as label, count(r) as n
        ORDER BY n DESC
        LIMIT 50
        """
        by_label={}
        for rec in s.run(q5, tid=tenant_id, pid=project_id, start=start):
            label = (rec.get("label") or "").strip() or "(unset)"
            by_label[label] = int(rec.get("n") or 0)
        out["by_label_reviewed"] = by_label

    drv.close()
    return out
