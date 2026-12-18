"""LLM providers behind one call: complete_json(system, user) -> JSON text."""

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

    def complete_json(self, system: str, user: str) -> str: ...


class GroqLLM:
    def __init__(self, api_key: str, model: str, http: httpx.Client | None = None) -> None:
        if not api_key:
            raise LLMError("GROQ_API_KEY is not set")
        self._api_key = api_key
        self.model = model
        self.http = http or httpx.Client(timeout=60)

    def complete_json(self, system: str, user: str) -> str:
        body: dict = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if "gpt-oss" in self.model:  # reasoning model: keep reasoning short and out of the reply
            body |= {"reasoning_effort": "low", "include_reasoning": False}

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
            return response.json()["choices"][0]["message"]["content"]
        raise LLMError("groq: too many retries")


class OllamaLLM:
    def __init__(self, base_url: str, model: str, http: httpx.Client | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.http = http or httpx.Client(timeout=180)

    def complete_json(self, system: str, user: str) -> str:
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
        return response.json()["message"]["content"]


def make_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "ollama":
        return OllamaLLM(settings.ollama_url, settings.llm_model)
    return GroqLLM(settings.groq_api_key, settings.llm_model)
