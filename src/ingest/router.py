import os, uuid, time
from typing import List, Dict
from src.ingest.zip_safe import safe_extract_zip
from src.ingest.parsers.dispatch import parse_file

SKIP_EXTS = {".exe",".dll",".bat",".cmd"}

def _audit(event: dict):
    try:
        from src.audit.worm_logger import write
        write(event)
    except Exception:
        pass

def route_input(path: str, work_dir: str, depth: int = 0) -> List[Dict]:
    os.makedirs(work_dir, exist_ok=True)
    ext = os.path.splitext(path)[1].lower()

    results: List[Dict] = []
    if ext == ".zip":
        dest = os.path.join(work_dir, f"unz_{uuid.uuid4().hex}")
        try:
            z = safe_extract_zip(path, dest, depth=depth)
            if z.blocked:
                _audit({
                    "ts": int(time.time()*1000),
                    "event": "zip_blocked_entries",
                    "zip_path": path,
                    "depth": depth,
                    "blocked_count": len(z.blocked),
                    "blocked": z.blocked[:50]
                })
            for p in z.extracted_paths:
                results.extend(route_input(p, work_dir, depth=depth+1))
        except Exception as e:
            _audit({
                "ts": int(time.time()*1000),
                "event": "zip_extract_failed",
                "zip_path": path,
                "depth": depth,
                "error": str(e)
            })
        return results

    if ext in SKIP_EXTS:
        _audit({
            "ts": int(time.time()*1000),
            "event": "file_skipped",
            "path": path,
            "reason": "skip_ext"
        })
        return results

    parsed = parse_file(path)
    parsed["source_path"] = path
    results.append(parsed)
    return results
