import re
from dataclasses import dataclass
from typing import List

# Allow optional leading spaces before headers
HDR = re.compile(r"^\s*(#{1,6})\s+(.+)$", re.MULTILINE)

@dataclass
class Chunk:
    section: str
    start: int
    end: int
    text: str

def is_table_line(line: str) -> bool:
    return ("|" in line) and (line.count("|") >= 2)

def structured_chunks(markdown: str, max_chars: int = 800, overlap: int = 80) -> List[Chunk]:
    """Chunk markdown by headers while keeping offsets against the original string."""
    text = (markdown or "")
    if not text.strip():
        return []

    matches = list(HDR.finditer(text))
    spans = []

    # If no headers found, just fall back to sliding window.
    if not matches:
        i = 0
        n = len(text)
        while i < n:
            j = min(n, i + int(max_chars))
            spans.append(Chunk(section="", start=i, end=j, text=text[i:j]))
            if j == n:
                break
            i = max(0, j - int(overlap))
        return spans

    # Build section spans
    for idx, m in enumerate(matches):
        sec = (m.group(2) or "").strip()
        start = m.start()
        end = matches[idx+1].start() if idx+1 < len(matches) else len(text)
        spans.append((sec, start, end))

    # Split each section span to max_chars (keep tables together)
    out: List[Chunk] = []
    for sec, a, b in spans:
        block = text[a:b]
        if len(block) <= max_chars:
            out.append(Chunk(section=sec, start=a, end=b, text=block))
            continue

        # Table-aware splitting: keep contiguous table lines as a unit
        lines = block.splitlines(True)  # keep newlines
        cursor = a
        buf = ""
        buf_start = cursor
        in_table = False

        def flush():
            nonlocal buf, buf_start
            if buf.strip():
                out.append(Chunk(section=sec, start=buf_start, end=buf_start+len(buf), text=buf))
            buf = ""
            buf_start = None

        for ln in lines:
            is_tbl = is_table_line(ln)
            if buf_start is None:
                buf_start = cursor

            if is_tbl:
                in_table = True
            else:
                if in_table:
                    # leaving table
                    in_table = False

            # if adding this line exceeds max_chars and not currently in a table, flush
            if (len(buf) + len(ln) > max_chars) and (not in_table):
                flush()
                buf_start = cursor

            buf += ln
            cursor += len(ln)

        flush()

    return out
