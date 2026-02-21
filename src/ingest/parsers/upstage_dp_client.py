import requests
from src.common.config import env

def upstage_document_parse(file_path: str) -> dict:
    url = env("UPSTAGE_DP_URL")
    key = env("UPSTAGE_API_KEY")
    out_fmt = env("UPSTAGE_DP_OUTPUT","markdown")
    ocr = env("UPSTAGE_DP_OCR","auto")
    timeout = int(env("UPSTAGE_DP_TIMEOUT_SEC","120"))

    files = {"document": open(file_path,"rb")}
    data = {"output": out_fmt, "ocr": ocr}

    r = requests.post(
        url,
        headers={"Authorization": f"Bearer {key}"},
        files=files,
        data=data,
        timeout=timeout
    )
    r.raise_for_status()
    return r.json()
