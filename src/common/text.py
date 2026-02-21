def chunk_text(text: str, chunk_size: int = 500, overlap: int = 80, *, strip: bool = False):
    """Return list of (start,end,substring) spans.

    Offsets are based on the input string. By default we do **not** strip,
    so chunk_offset_start/end can be used for UI highlighting reliably.
    """
    text = (text or "")
    if strip:
        text = text.strip()
    out = []
    i = 0
    n = len(text)
    while i < n:
        j = min(n, i + int(chunk_size))
        out.append((i, j, text[i:j]))
        if j == n:
            break
        i = max(0, j - int(overlap))
    return out
