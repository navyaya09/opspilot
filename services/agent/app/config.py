"""Agent settings, read from environment variables. Secret fields are excluded from repr()."""

import os
from dataclasses import dataclass, field

DEFAULT_MODELS = {
    # Groq has no Llama chat model at the moment; gpt-oss-120b is its strongest open-weights model.
    "groq": "openai/gpt-oss-120b",
    "ollama": "llama3.1:8b",
}


@dataclass(frozen=True)
class Settings:
    llm_provider: str = "groq"
    llm_model: str = DEFAULT_MODELS["groq"]
    groq_api_key: str = field(default="", repr=False)
    ollama_url: str = "http://host.docker.internal:11434"
    prometheus_url: str = "http://localhost:9090"
    namespace: str = "opspilot"
    target_deployment: str = "orders"
    database_url: str = field(default="sqlite:///./agent.db", repr=False)
    github_token: str = field(default="", repr=False)
    github_repo: str = ""
    confidence_threshold: float = 0.6
    window_minutes: int = 15
    wide_window_minutes: int = 60
    log_level: str = "INFO"


def load_settings() -> Settings:
    provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
    if provider not in DEFAULT_MODELS:
        raise ValueError(f"LLM_PROVIDER must be one of {sorted(DEFAULT_MODELS)}, got {provider!r}")
    return Settings(
        llm_provider=provider,
        llm_model=os.getenv("LLM_MODEL") or DEFAULT_MODELS[provider],
        groq_api_key=os.getenv("GROQ_API_KEY", ""),
        ollama_url=os.getenv("OLLAMA_URL", Settings.ollama_url),
        prometheus_url=os.getenv("PROMETHEUS_URL", Settings.prometheus_url).rstrip("/"),
        namespace=os.getenv("K8S_NAMESPACE", Settings.namespace),
        target_deployment=os.getenv("TARGET_DEPLOYMENT", Settings.target_deployment),
        database_url=os.getenv("DATABASE_URL", Settings.database_url),
        github_token=os.getenv("GITHUB_TOKEN", ""),
        github_repo=os.getenv("GITHUB_REPO", ""),
        confidence_threshold=float(os.getenv("CONFIDENCE_THRESHOLD", "0.6")),
        window_minutes=int(os.getenv("WINDOW_MINUTES", "15")),
        wide_window_minutes=int(os.getenv("WIDE_WINDOW_MINUTES", "60")),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )
