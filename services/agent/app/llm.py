"""LLM providers behind one call: complete_json(system, user, usage=None) -> JSON text.

Pass a dict from new_usage() as `usage` to have each call's token counts added to it (one dict
per investigation, so concurrent investigations don't mix their numbers)."""

import logging
import time
from typing import Protocol

import httpx

from app.config import Settings

logger = logging.getLogger("agent.llm")

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


class LLMError(RuntimeError):
    pass


class LLMClient(Protocol):
    model: str

    def complete_json(self, system: str, user: str, usage: dict | None = None) -> str: ...


def new_usage(model: str) -> dict:
    return {"model": model, "calls": 0, "prompt_tokens": 0, "cached_prompt_tokens": 0, "completion_tokens": 0}


def add_usage(usage: dict | None, prompt: int, completion: int, cached: int = 0) -> None:
    if usage is None:
        return
    usage["calls"] = usage.get("calls", 0) + 1
    usage["prompt_tokens"] = usage.get("prompt_tokens", 0) + prompt
    usage["cached_prompt_tokens"] = usage.get("cached_prompt_tokens", 0) + cached
    usage["completion_tokens"] = usage.get("completion_tokens", 0) + completion


class GroqLLM:
    def __init__(self, api_key: str, model: str, http: httpx.Client | None = None) -> None:
        if not api_key:
            raise LLMError("GROQ_API_KEY is not set")
        self._api_key = api_key
        self.model = model
        self.http = http or httpx.Client(timeout=60)

    def request_body(self, system: str, user: str) -> dict:
        body: dict = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if "gpt-oss" in self.model:  # reasoning model: keep reasoning short and out of the reply
            body |= {"reasoning_effort": "low", "include_reasoning": False}
        return body

    def complete_json(self, system: str, user: str, usage: dict | None = None) -> str:
        body = self.request_body(system, user)
        for attempt in range(3):
            response = self.http.post(
                GROQ_URL, json=body, headers={"Authorization": f"Bearer {self._api_key}"}
            )
            if response.status_code == 429 or response.status_code >= 500:
                wait = float(response.headers.get("retry-after", 2 * (attempt + 1)))
                logger.warning("groq retry", extra={"status": response.status_code, "wait_s": wait})
                time.sleep(min(wait, 20))
                continue
            if response.status_code != 200:
                message = response.json().get("error", {}).get("message", "") if response.content else ""
                raise LLMError(f"groq returned HTTP {response.status_code}: {message[:200]}")
            data = response.json()
            counts = data.get("usage") or {}
            add_usage(
                usage,
                prompt=counts.get("prompt_tokens", 0),
                completion=counts.get("completion_tokens", 0),  # includes reasoning tokens
                cached=(counts.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
            )
            return data["choices"][0]["message"]["content"]
        raise LLMError("groq: too many retries")


class OllamaLLM:
    def __init__(self, base_url: str, model: str, http: httpx.Client | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.http = http or httpx.Client(timeout=180)

    def complete_json(self, system: str, user: str, usage: dict | None = None) -> str:
        response = self.http.post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "format": "json",
                "stream": False,
                "options": {"temperature": 0},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
        )
        if response.status_code != 200:
            raise LLMError(f"ollama returned HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        add_usage(usage, prompt=data.get("prompt_eval_count", 0), completion=data.get("eval_count", 0))
        return data["message"]["content"]


def make_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "ollama":
        return OllamaLLM(settings.ollama_url, settings.llm_model)
    return GroqLLM(settings.groq_api_key, settings.llm_model)
