def snippet_by_security(text: str, lvl: str) -> str:
    if lvl == "critical":
        return "[REDACTED: CRITICAL CONTENT]"
    if lvl in ("confidential-high","confidential"):
        return (text or "")[:200]
    if lvl == "public":
        return (text or "")[:400]
    return (text or "")[:300]
