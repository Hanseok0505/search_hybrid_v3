from __future__ import annotations
import re
from dataclasses import dataclass
from typing import List, Tuple, Dict, Any, Optional

from src.common.text import chunk_text
from src.ingest.chunking.structured_chunker import structured_chunks, Chunk as MdChunk

# Document-type aware chunking presets (tuned for construction docs)
DOC_TYPE_PRESETS: Dict[str, Dict[str, Any]] = {
    # 회의록: 질문/답변, Action Item이 많아 더 촘촘히
    "meeting_minutes": {"chunk_size": 450, "overlap": 140, "mode": "paragraph"},
    # 주간/월간 보고: 섹션이 크므로 조금 더 크게
    "weekly_report": {"chunk_size": 700, "overlap": 110, "mode": "paragraph"},
    "monthly_report": {"chunk_size": 800, "overlap": 110, "mode": "paragraph"},
    # 공정표/BOQ: 표 형태가 많아 table-aware
    "schedule": {"chunk_size": 950, "overlap": 60, "mode": "table"},
    "boq": {"chunk_size": 1000, "overlap": 60, "mode": "table"},
    # 계약/시방서: 문단 기준
    "spec": {"chunk_size": 850, "overlap": 90, "mode": "paragraph"},
    "contract": {"chunk_size": 850, "overlap": 90, "mode": "paragraph"},
    # 품질/안전: 조치/원인 중심
    "quality": {"chunk_size": 650, "overlap": 100, "mode": "paragraph"},
    "safety": {"chunk_size": 650, "overlap": 100, "mode": "paragraph"},
}

DEFAULT_PRESET = {"chunk_size": 650, "overlap": 90, "mode": "paragraph"}

@dataclass
class Span:
    section: str
    start: int
    end: int
    text: str

TABLE_LINE = re.compile(r"(\t|\|).{8,}")

def _preset(doc_type: str | None) -> Dict[str, Any]:
    return DOC_TYPE_PRESETS.get((doc_type or "").lower(), DEFAULT_PRESET)

def _looks_like_markdown(text: str) -> bool:
    t = text or ""
    if "# " in t or "\n# " in t or "\n## " in t:
        return True
    # tables in markdown
    if t.count("|") > 10 and "\n|" in t:
        return True
    return False

def _paragraph_spans(text: str, chunk_size: int, overlap: int) -> List[Span]:
    s = text or ""
    if not s.strip():
        return []
    # split by blank lines, keep offsets
    out: List[Span] = []
    n = len(s)
    # find paragraph boundaries
    paras = []
    start = 0
    i = 0
    while i < n:
        if s[i:i+2] == "\n\n":
            end = i+2
            paras.append((start, end))
            start = end
            i = end
            continue
        i += 1
    if start < n:
        paras.append((start, n))

    # group paragraphs until chunk_size
    buf_start = None
    buf_end = None
    for a,b in paras:
        if buf_start is None:
            buf_start, buf_end = a, b
        elif (b - buf_start) <= chunk_size:
            buf_end = b
        else:
            seg = s[buf_start:buf_end]
            if (buf_end - buf_start) > chunk_size:
                # too long single paragraph -> fallback to sliding window inside this range
                for i,j,sub in chunk_text(seg, chunk_size=chunk_size, overlap=overlap):
                    out.append(Span(section="", start=buf_start+i, end=buf_start+j, text=sub))
            else:
                out.append(Span(section="", start=buf_start, end=buf_end, text=seg))
            # start new buffer
            buf_start, buf_end = a, b

    if buf_start is not None:
        seg = s[buf_start:buf_end]
        if (buf_end - buf_start) > chunk_size:
            for i,j,sub in chunk_text(seg, chunk_size=chunk_size, overlap=overlap):
                out.append(Span(section="", start=buf_start+i, end=buf_start+j, text=sub))
        else:
            out.append(Span(section="", start=buf_start, end=buf_end, text=seg))

    return out

def _table_spans(text: str, chunk_size: int, overlap: int) -> List[Span]:
    """Table-aware spans: keep contiguous tabular lines together."""
    s = text or ""
    if not s.strip():
        return []
    lines = s.splitlines(True)  # keep newlines
    out: List[Span] = []

    cursor = 0
    buf = ""
    buf_start = 0
    in_tbl = False

    def flush(section=""):
        nonlocal buf, buf_start
        if buf.strip():
            out.append(Span(section=section, start=buf_start, end=buf_start+len(buf), text=buf))
        buf = ""

    for ln in lines:
        is_tbl = bool(TABLE_LINE.search(ln)) and (ln.count("|") >= 2 or "\t" in ln)
        if is_tbl and not in_tbl:
            # entering table: flush paragraph buffer
            flush(section="paragraph")
            buf_start = cursor
            in_tbl = True
            buf = ""
        if (not is_tbl) and in_tbl:
            # leaving table
            flush(section="table")
            buf_start = cursor
            in_tbl = False
            buf = ""

        # size control (only outside table)
        if (not in_tbl) and (len(buf) + len(ln) > chunk_size):
            flush(section="paragraph")
            buf_start = cursor
            buf = ""

        buf += ln
        cursor += len(ln)

    flush(section="table" if in_tbl else "paragraph")

    # very large table chunks -> split with sliding window
    final: List[Span] = []
    for sp in out:
        if (sp.end - sp.start) <= chunk_size:
            final.append(sp)
        else:
            seg = sp.text
            for i,j,sub in chunk_text(seg, chunk_size=chunk_size, overlap=overlap):
                final.append(Span(section=sp.section, start=sp.start+i, end=sp.start+j, text=sub))
    return final

def build_spans(body: str, doc_type: str | None = None, *, dp_used: bool = False) -> List[Span]:
    preset = _preset(doc_type)
    chunk_size = int(preset.get("chunk_size", DEFAULT_PRESET["chunk_size"]))
    overlap = int(preset.get("overlap", DEFAULT_PRESET["overlap"]))
    mode = preset.get("mode", DEFAULT_PRESET["mode"])

    # If DP produced markdown, prefer structured chunks with headers.
    if dp_used and _looks_like_markdown(body):
        chunks: List[MdChunk] = structured_chunks(body, max_chars=max(chunk_size, 700), overlap=overlap)
        return [Span(section=c.section or "", start=c.start, end=c.end, text=c.text) for c in chunks]

    if mode == "table":
        return _table_spans(body, chunk_size=chunk_size, overlap=overlap)

    # default paragraph-based
    spans = _paragraph_spans(body, chunk_size=chunk_size, overlap=overlap)
    if spans:
        return spans

    # fallback sliding window
    return [Span(section="", start=i, end=j, text=sub) for i,j,sub in chunk_text(body, chunk_size=chunk_size, overlap=overlap)]
