import os, sys

# allow running as "python scripts/xxx.py" without PYTHONPATH
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.softlink.sla_tick import tick_sla
from src.common.config import env


if __name__ == "__main__":
    out = tick_sla(env("TENANT_ID"), env("DEFAULT_PROJECT_ID"))
    print(out)
