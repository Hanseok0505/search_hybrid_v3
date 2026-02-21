import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.softlink.admin_store import expire_old
from src.common.config import env

if __name__ == "__main__":
    ttl = int(env("SOFTLINK_TTL_SECONDS","604800"))
    n = expire_old(env("TENANT_ID"), env("DEFAULT_PROJECT_ID"), ttl_seconds=ttl)
    print("expired:", n)
