import re

RX = {
    "CO": re.compile(r"\bCO-\d{4}-\d+\b"),
    "NCR": re.compile(r"\bNCR-\d{4}-\d+\b"),
    "RFI": re.compile(r"\bRFI-\d{4}-\d+\b"),
    "DRAWING": re.compile(r"\b[A-Z]-\d{3}\b"),
    "REV": re.compile(r"\bRev\.?\s*([A-Z])\b", re.IGNORECASE),
    "MONEY_EOK": re.compile(r"(\d+(?:\.\d+)?)\s*억"),
    "DELAY_DAY": re.compile(r"(\d+)\s*일\s*지연"),
    "SPEC": re.compile(r"\b(SM\d{3}|M\d{2}\s*10\.9|M\d{2}|t=\d+mm|10\.9)\b", re.IGNORECASE),
    "ACT": re.compile(r"\bACT-[A-Z0-9-]+\b")
}

def extract_signals(text: str):
    text = text or ""
    out = []

    def add(kind, value=None, num=None, unit=None, span=None):
        s = {"kind": kind}
        if value is not None: s["value"] = str(value)
        if num is not None: s["num"] = float(num)
        if unit is not None: s["unit"] = unit
        if span is not None:
            s["span_start"], s["span_end"] = span
        out.append(s)

    for m in RX["CO"].finditer(text):
        add("CO_NO", m.group(0), span=(m.start(), m.end()))
    for m in RX["NCR"].finditer(text):
        add("NCR_NO", m.group(0), span=(m.start(), m.end()))
    for m in RX["RFI"].finditer(text):
        add("RFI_NO", m.group(0), span=(m.start(), m.end()))
    for m in RX["DRAWING"].finditer(text):
        add("DRAWING_NO", m.group(0), span=(m.start(), m.end()))
    for m in RX["REV"].finditer(text):
        add("REV", m.group(1).upper(), span=(m.start(), m.end()))
    for m in RX["MONEY_EOK"].finditer(text):
        add("MONEY", m.group(0), num=m.group(1), unit="억", span=(m.start(), m.end()))
    for m in RX["DELAY_DAY"].finditer(text):
        add("DELAY_DAY", m.group(0), num=m.group(1), unit="day", span=(m.start(), m.end()))
    for m in RX["SPEC"].finditer(text):
        add("MATERIAL_SPEC", m.group(0), span=(m.start(), m.end()))
    for m in RX["ACT"].finditer(text):
        add("ACTIVITY_ID", m.group(0), span=(m.start(), m.end()))

    return out

def signals_to_refs(signals: list[dict]) -> dict:
    refs = {}
    for s in signals:
        k = s.get("kind")
        v = s.get("value")
        if not v:
            continue
        if k == "DRAWING_NO": refs["drawing_no"] = v
        if k == "REV": refs["drawing_rev"] = v
        if k == "CO_NO": refs["co_no"] = v
        if k == "NCR_NO": refs["ncr_no"] = v
        if k == "RFI_NO": refs["rfi_no"] = v
        if k == "ACTIVITY_ID": refs["activity_id"] = v
    return refs
