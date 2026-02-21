import os, json, time
BASE="runtime/audit"

def write(event: dict):
    day = time.strftime("%Y-%m-%d")
    path = os.path.join(BASE, day)
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "audit.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
