import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.entities.entity_ingest import ingest_from_csv
from src.common.config import env

if __name__ == "__main__":
    path = env("ENTITY_CSV_PATH", "sample_data/entities.csv")
    n = ingest_from_csv(path, env("TENANT_ID"), env("DEFAULT_PROJECT_ID"))
    print("ingested entities:", n)
