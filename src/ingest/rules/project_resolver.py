import re, yaml
from src.common.config import env

def load_rules():
    path = env("PROJECT_RULES_PATH","config/project_rules.yaml")
    with open(path,"r",encoding="utf-8") as f:
        return yaml.safe_load(f)

def resolve_project_id(file_path: str, filename: str, tika_meta: dict | None) -> str:
    ruleset = load_rules()
    default_pid = ruleset.get("defaults",{}).get("project_id", env("DEFAULT_PROJECT_ID"))
    p = (file_path or "").lower()
    fn = (filename or "")
    meta = tika_meta or {}

    for r in ruleset.get("rules",[]):
        t = r.get("type")
        if t == "path_contains" and r.get("value","").lower() in p:
            return r["project_id"]
        if t == "filename_regex" and re.search(r["value"], fn):
            return r["project_id"]
        if t == "meta_regex":
            mk = r.get("meta_key")
            mv = str(meta.get(mk,""))
            m = re.search(r["value"], mv)
            if m:
                g = r.get("project_id_capture_group")
                return m.group(int(g)) if g is not None else r.get("project_id", default_pid)

    return default_pid
