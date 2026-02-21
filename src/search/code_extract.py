from __future__ import annotations

import re
from typing import List

# Common construction identifiers
PATTERNS = [
    re.compile(r"\bCO[-_]?\d{2,4}[-_]?\d{1,6}\b", re.IGNORECASE),
    re.compile(r"\bNCR[-_]?\d{2,4}[-_]?\d{1,6}\b", re.IGNORECASE),
    re.compile(r"\bRFI[-_]?\d{2,4}[-_]?\d{1,6}\b", re.IGNORECASE),
    re.compile(r"\bACT[-_]?\d{2,4}[-_]?\d{1,6}\b", re.IGNORECASE),
    # Drawing-ish codes (very permissive; keep short list)
    re.compile(r"\bDWG[-_]?\d{2,8}\b", re.IGNORECASE),
]

def extract_codes(q: str) -> List[str]:
    q = (q or "").strip()
    if not q:
        return []
    found=[]
    for p in PATTERNS:
        for m in p.findall(q):
            s = m.upper().replace("_","-")
            found.append(s)
    # de-dup preserve order
    out=[]
    seen=set()
    for x in found:
        if x in seen:
            continue
        seen.add(x)
        out.append(x)
    return out
