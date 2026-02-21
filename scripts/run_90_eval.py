import json, math, re, time
from pathlib import Path
import os, sys
import argparse

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.search.search_entry import search
from src.agent.entry import run_chat_agent
from src.common.config import env
from src.security.access_control import allowed_sec_levels, normalize_requested_sec
from src.agent.citation_enforcer import claim_citation_stats


def load_queries(path="eval/queries.jsonl"):
    qs=[]
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line=line.strip()
        if not line: 
            continue
        qs.append(json.loads(line))
    return qs


def dcg(rels):
    s=0.0
    for i,r in enumerate(rels, start=1):
        if r:
            s += 1.0 / math.log2(i+1)
    return s


def ndcg_at_k(relevant_set, ranked_doc_ids, k):
    rels=[1 if d in relevant_set else 0 for d in ranked_doc_ids[:k]]
    idcg = dcg([1]*min(k, len(relevant_set))) if relevant_set else 0.0
    return (dcg(rels)/idcg) if idcg>0 else 0.0


def eval_retrieval_once(q, tenant_id, acl_terms, sec_levels, topk=10):
    out = search(q["query"], tenant_id, q["project_id"], acl_terms, sec_levels, topk=topk, include_approved_links=True)
    ranked=[]
    for r in out["results"]:
        did=r.get("doc_id")
        if did and did not in ranked:
            ranked.append(did)
    rel=set(q.get("relevant_doc_ids",[]))
    hit=len([d for d in ranked[:topk] if d in rel])
    recall = (hit/len(rel)) if rel else 0.0
    rr=0.0
    for i,d in enumerate(ranked[:topk], start=1):
        if d in rel:
            rr=1.0/i
            break
    nd=ndcg_at_k(rel, ranked, topk)
    return {
        "intent": out.get("intent"), 
        "ranked": ranked[:topk], 
        "recall": recall, 
        "mrr": rr, 
        "ndcg": nd,
        "rerank_mode": (out.get("rerank_mode") if isinstance(out, dict) else None),
        "vector_degraded": ((out.get("degraded") or {}).get("vector") if isinstance(out, dict) else None),
    }


_RX_CITE = re.compile(r"\[C\d+\]")


def usefulness_proxy(answer: str) -> float:
    a = (answer or "")
    if not a.strip():
        return 0.0
    cites = len(_RX_CITE.findall(a))
    bullets = a.count("\n-") + a.count("\n•") + a.count("\n*")
    score = 0.0
    if len(a) >= 400:
        score += 0.25
    if bullets >= 2:
        score += 0.25
    if ("다음 액션" in a) or ("권장" in a) or ("제안" in a):
        score += 0.25
    if cites >= 3:
        score += 0.25
    return round(min(1.0, score), 4)


def eval_chat_once(q, tenant_id, acl_terms, sec_levels, topk=10):
    t0 = time.time()
    out = run_chat_agent(
        q["query"],
        tenant_id,
        q["project_id"],
        acl_terms=acl_terms,
        sec_levels=sec_levels,
        topk=topk,
        history=[],
        debug=False,
    )
    dt = time.time() - t0
    answer = (out.get("answer") or "")
    cs = claim_citation_stats(answer)
    cites = len(_RX_CITE.findall(answer))
    return {
        "intent": out.get("intent"),
        "answer_len": len(answer),
        "citations": cites,
        "claim_citation_coverage": cs.get("claim_lines_coverage"),
        "claim_lines_missing": cs.get("claim_lines_missing_citation"),
        "usefulness_proxy": usefulness_proxy(answer),
        "latency_sec": round(dt, 3),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["retrieval","chat","both"], default="retrieval")
    ap.add_argument("--topk", type=int, default=10)
    ap.add_argument("--queries", default="eval/queries.jsonl")
    args = ap.parse_args()

    tenant_id = env("TENANT_ID")
    # MVP: service ACL
    raw = env("WORKER_ACL_TERMS","role:pm,group:site-001")
    acl_terms = [x.strip() for x in raw.split(",") if x.strip()]
    # for eval, allow default levels
    sec_levels = normalize_requested_sec(["public","low","confidential-high"], allowed_sec_levels({"roles":["pm"]}))

    qs = load_queries(args.queries)
    rows=[]
    for q in qs:
        row = dict(q)
        if args.mode in ("retrieval","both"):
            row.update(eval_retrieval_once(q, tenant_id, acl_terms, sec_levels, topk=args.topk))
        if args.mode in ("chat","both"):
            row.update(eval_chat_once(q, tenant_id, acl_terms, sec_levels, topk=args.topk))
        rows.append(row)

    avg={}
    if rows and args.mode in ("retrieval","both"):
        avg.update({
            "n": len(rows),
            "recall@k": sum(r.get("recall",0) for r in rows)/len(rows),
            "mrr@k": sum(r.get("mrr",0) for r in rows)/len(rows),
            "ndcg@k": sum(r.get("ndcg",0) for r in rows)/len(rows),
        })
    if rows and args.mode in ("chat","both"):
        avg.update({
            "claim_citation_coverage": sum(float(r.get("claim_citation_coverage") or 0.0) for r in rows)/len(rows),
            "usefulness_proxy": sum(float(r.get("usefulness_proxy") or 0.0) for r in rows)/len(rows),
        })

    print(json.dumps({"avg": avg, "rows": rows}, ensure_ascii=False, indent=2))
