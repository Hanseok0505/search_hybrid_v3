from difflib import SequenceMatcher

def locate_span(text: str, span: str, min_ratio: float = 0.72):
    text = text or ""
    span = (span or "").strip()
    if not span or not text:
        return None

    idx = text.find(span)
    if idx >= 0:
        return (idx, idx + len(span))

    probe = span[:120]
    if len(probe) < 20:
        return None

    candidates=[]
    start=0
    while True:
        j = text.find(probe[:40], start)
        if j < 0:
            break
        candidates.append(j)
        start = j + 1
        if len(candidates) > 50:
            break

    best=None
    best_r=0.0
    for j in candidates:
        window = text[j:j+max(300, len(span))]
        r = SequenceMatcher(None, span, window[:len(span)]).ratio()
        if r > best_r:
            best_r=r
            best=(j, j + min(len(window), len(span)))
    if best and best_r >= min_ratio:
        return best
    return None
