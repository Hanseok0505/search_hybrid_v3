from pydantic import BaseModel
from typing import Literal, Optional
import time, os

EVENT_DIR="runtime/events"
os.makedirs(EVENT_DIR, exist_ok=True)

class UXEvent(BaseModel):
    ts: int = int(time.time()*1000)
    tenant_id: str
    project_id: str
    user: str
    query_hash: str
    event: Literal["impression","click","open","download","thumb_up","thumb_down"]
    doc_id: Optional[str]=None
    chunk_id: Optional[str]=None
    rank: Optional[int]=None
    intent: Optional[str]=None
    doc_type: Optional[str]=None

def append_event(e: UXEvent):
    day = time.strftime("%Y-%m-%d")
    with open(os.path.join(EVENT_DIR, f"ux_{day}.jsonl"), "a", encoding="utf-8") as f:
        f.write(e.model_dump_json(ensure_ascii=False)+"\n")
