from __future__ import annotations

"""LLM Gateway abstraction.

Goals
-----
- Support OpenAI-compatible gateways via plain HTTP (requests).
- Optionally leverage LangChain's ChatOpenAI when installed (recommended for orchestration).
- Provide small helpers for JSON-only responses with robust parsing.

We keep this module self-contained so other parts of the system can use a single entrypoint.
"""

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests

from src.common.config import env, env_bool


try:
    # Optional: preferred runtime when installed
    from langchain_openai import ChatOpenAI  # type: ignore
    from langchain_core.messages import HumanMessage, SystemMessage  # type: ignore

    _HAS_LANGCHAIN = True
except Exception:
    ChatOpenAI = None  # type: ignore
    HumanMessage = None  # type: ignore
    SystemMessage = None  # type: ignore
    _HAS_LANGCHAIN = False


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def _llm_available() -> bool:
    return bool(os.getenv("LLM_API_BASE", "").strip()) and bool(os.getenv("LLM_API_KEY", "").strip()) and bool(
        os.getenv("LLM_MODEL", "").strip()
    )


def _try_extract_json(text: str) -> Optional[dict]:
    if not text:
        return None
    text = text.strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass

    # Heuristic: extract the largest {...} block
    m = _JSON_RE.search(text)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


@dataclass
class LLMResponse:
    text: str
    raw: Optional[dict] = None


class LLMGateway:
    def __init__(self):
        self.enabled = env_bool("LLM_ENABLED", "true") and _llm_available()
        self.prefer_langchain = env_bool("LC_ENABLED", "true") and _HAS_LANGCHAIN

    def chat_text(
        self,
        messages: List[Dict[str, str]],
        *,
        max_tokens: int = 600,
        temperature: float = 0.2,
        timeout: int = 60,
        json_mode: bool = False,
    ) -> LLMResponse:
        """Return assistant text.

        messages: list of {role: system|user|assistant, content: ...}
        """
        if not self.enabled:
            raise RuntimeError("LLM not configured (LLM_API_BASE/KEY/MODEL)")

        if self.prefer_langchain:
            return self._chat_text_langchain(messages, max_tokens=max_tokens, temperature=temperature, timeout=timeout, json_mode=json_mode)
        return self._chat_text_http(messages, max_tokens=max_tokens, temperature=temperature, timeout=timeout, json_mode=json_mode)

    def chat_json(
        self,
        messages: List[Dict[str, str]],
        *,
        max_tokens: int = 400,
        temperature: float = 0.0,
        timeout: int = 60,
    ) -> dict:
        """Ask for JSON-only output and parse it.

        This does not *require* JSON mode support on the gateway; we enforce JSON via prompt and parse.
        """
        resp = self.chat_text(messages, max_tokens=max_tokens, temperature=temperature, timeout=timeout, json_mode=True)
        obj = _try_extract_json(resp.text)
        if obj is None:
            raise ValueError("Failed to parse JSON from LLM")
        return obj

    def _chat_text_http(self, messages: List[Dict[str, str]], *, max_tokens: int, temperature: float, timeout: int, json_mode: bool) -> LLMResponse:
        url = f"{env('LLM_API_BASE').rstrip('/')}/chat/completions"
        payload: Dict[str, Any] = {
            "model": env("LLM_MODEL"),
            "messages": messages,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
        }
        # Optional: if gateway supports it (OpenAI response_format).
        if json_mode and env_bool("LLM_RESPONSE_FORMAT_JSON", "false"):
            payload["response_format"] = {"type": "json_object"}

        r = requests.post(
            url,
            json=payload,
            headers={"Authorization": f"Bearer {env('LLM_API_KEY')}"},
            timeout=timeout,
        )
        r.raise_for_status()
        raw = r.json()
        txt = raw.get("choices", [{}])[0].get("message", {}).get("content", "")
        return LLMResponse(text=txt or "", raw=raw if isinstance(raw, dict) else None)

    def _chat_text_langchain(
        self, messages: List[Dict[str, str]], *, max_tokens: int, temperature: float, timeout: int, json_mode: bool
    ) -> LLMResponse:
        # Build a ChatOpenAI instance per call to keep parameters explicit.
        # (LangChain objects are lightweight; caching is optional.)
        model_kwargs: Dict[str, Any] = {}
        if json_mode and env_bool("LLM_RESPONSE_FORMAT_JSON", "false"):
            model_kwargs["response_format"] = {"type": "json_object"}

        try:
            llm = ChatOpenAI(
                model=env("LLM_MODEL"),
                temperature=float(temperature),
                max_tokens=int(max_tokens),
                timeout=timeout,
                openai_api_key=env("LLM_API_KEY"),
                openai_api_base=env("LLM_API_BASE"),
                model_kwargs=model_kwargs,
            )
        except TypeError:
            # Compat: some versions use different param names
            llm = ChatOpenAI(
                model=env("LLM_MODEL"),
                temperature=float(temperature),
                max_tokens=int(max_tokens),
                request_timeout=timeout,
                openai_api_key=env("LLM_API_KEY"),
                openai_api_base=env("LLM_API_BASE"),
                model_kwargs=model_kwargs,
            )

        lc_msgs = []
        for m in messages:
            role = (m.get("role") or "").strip().lower()
            content = m.get("content") or ""
            if role == "system":
                lc_msgs.append(SystemMessage(content=content))
            else:
                lc_msgs.append(HumanMessage(content=content))
        out = llm.invoke(lc_msgs)
        txt = getattr(out, "content", "") or ""
        return LLMResponse(text=txt)


gateway = LLMGateway()
