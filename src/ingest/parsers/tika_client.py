import requests
from src.common.config import env

def tika_extract(file_path: str) -> dict:
    url = env("TIKA_SERVER_URL").rstrip("/")
    timeout = int(env("TIKA_TIMEOUT_SEC","60"))

    meta_resp = requests.put(
        f"{url}/meta",
        data=open(file_path,"rb"),
        headers={"Accept":"application/json"},
        timeout=timeout
    )
    meta_resp.raise_for_status()
    meta = meta_resp.json()

    text_resp = requests.put(
        f"{url}/tika",
        data=open(file_path,"rb"),
        headers={"Accept":"text/plain"},
        timeout=timeout
    )
    text_resp.raise_for_status()
    text = text_resp.text or ""
    return {"text": text, "meta": meta}
