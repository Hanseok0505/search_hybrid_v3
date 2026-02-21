import requests
from src.common.config import env

def chat_completion(messages, max_tokens=600, temperature=0.2):
    r = requests.post(
        f"{env('LLM_API_BASE')}/chat/completions",
        json={"model": env("LLM_MODEL"), "messages": messages, "max_tokens": max_tokens, "temperature": temperature},
        headers={"Authorization": f"Bearer {env('LLM_API_KEY')}"},
        timeout=60
    )
    r.raise_for_status()
    return r.json()

def extract_text(resp: dict) -> str:
    return resp.get("choices",[{}])[0].get("message",{}).get("content","")
