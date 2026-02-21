import os, sys, tempfile, zipfile, shutil

# allow running as "python scripts/run_99_selftest.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.ingest.zip_safe import safe_extract_zip
from src.ingest.chunking.strategy import build_spans

def _make_zip(path, files: dict):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)

def test_zip_path_traversal():
    with tempfile.TemporaryDirectory() as td:
        zp=os.path.join(td,"t.zip")
        _make_zip(zp, {"../../evil.txt":"boom", "ok.txt":"ok"})
        outdir=os.path.join(td,"out")
        r=safe_extract_zip(zp, outdir)
        assert any(b[0].endswith("evil.txt") for b in r.blocked), r.blocked
        assert os.path.exists(os.path.join(outdir,"ok.txt"))
        assert not os.path.exists(os.path.join(td,"evil.txt"))
    return "zip_path_traversal: OK"

def test_chunk_offsets():
    body="A\n\nB\n\nC\n"
    spans=build_spans(body, doc_type="meeting_minutes", dp_used=False)
    assert spans and spans[0].start==0
    assert spans[-1].end <= len(body)
    return "chunk_offsets: OK"

def main():
    msgs=[]
    msgs.append(test_zip_path_traversal())
    msgs.append(test_chunk_offsets())
    print("\n".join(msgs))

if __name__=="__main__":
    main()
