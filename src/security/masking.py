import re, hashlib
PII_PATTERNS = {
  "resident_id": re.compile(r"\b\d{6}-\d{7}\b"),
  "phone": re.compile(r"\b01[016789]-\d{3,4}-\d{4}\b"),
  "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
  "account": re.compile(r"\b\d{2,4}-\d{2,4}-\d{4,}\b"),
}

def mask_text(text: str) -> str:
    s = text or ""
    for k,rx in PII_PATTERNS.items():
        s = rx.sub(f"[REDACTED:{k.upper()}]", s)
    return s

def hash_only(v: str) -> str:
    return hashlib.sha256((v or "").encode()).hexdigest()[:16]
