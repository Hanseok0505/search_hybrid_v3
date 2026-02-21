import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.ingest.pipeline import ingest_once
if __name__ == "__main__":
    print(ingest_once())
