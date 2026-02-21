import os, glob, json, hashlib
from elasticsearch import Elasticsearch, helpers
import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.common.config import env

def es():
    return Elasticsearch(env("ES_URL"), basic_auth=(env("ES_USER"), env("ES_PASS")), request_timeout=60)

def iter_events(base="runtime/audit"):
    for daydir in sorted(glob.glob(os.path.join(base, "*"))):
        p = os.path.join(daydir, "audit.jsonl")
        if not os.path.exists(p):
            continue
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line=line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except Exception:
                    continue

def main():
    idx = os.getenv("ES_AUDIT_INDEX","audit_index").strip()
    client = es()
    actions=[]
    n=0
    for ev in iter_events():
        raw = json.dumps(ev, sort_keys=True, ensure_ascii=False).encode("utf-8")
        _id = hashlib.sha1(raw).hexdigest()
        actions.append({"_op_type":"index","_index":idx,"_id":_id,"_source":ev})
        if len(actions) >= 500:
            helpers.bulk(client, actions, request_timeout=120)
            n += len(actions)
            actions=[]
    if actions:
        helpers.bulk(client, actions, request_timeout=120)
        n += len(actions)
    print("indexed audit events:", n)

if __name__ == "__main__":
    main()
