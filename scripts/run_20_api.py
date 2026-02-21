import os, sys
# allow running as "python scripts/run_20_api.py" without PYTHONPATH
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import uvicorn
if __name__ == "__main__":
    uvicorn.run("src.api.server:app", host="0.0.0.0", port=8080, reload=False)
