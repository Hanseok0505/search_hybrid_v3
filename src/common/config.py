import os
from dotenv import load_dotenv
load_dotenv()

def env(k: str, d=None):
    v = os.getenv(k, d)
    if v is None:
        raise RuntimeError(f"Missing env: {k}")
    return v

def env_bool(k: str, d="false") -> bool:
    return str(os.getenv(k, d)).lower() in ("1","true","yes","y","on")
