import json
from pathlib import Path

def load_json(p: str):
    return json.loads(Path(p).read_text(encoding="utf-8"))

def load_all():
    return {
        "project": load_json("sample_data/project.json"),
        "documents": load_json("sample_data/documents.json")
    }
