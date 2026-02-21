import re
RX = re.compile(r"\b(CO-|NCR-|RFI-|ACT-|[A-Z]-\d{3})")

def detect(q: str) -> str:
    if RX.search(q or ""):
        return "CODE_LOOKUP"
    ql = (q or "").lower()
    if any(x in ql for x in ["요약","원인","분석","대책"]):
        return "EXPLAIN_SUMMARY"
    return "GENERAL_SEARCH"
