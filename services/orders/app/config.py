"""Service settings, read once from environment variables."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    # Shared secret for the /admin/chaos endpoints. Empty disables them entirely.
    chaos_token: str
    service_name: str
    log_level: str


def load_settings() -> Settings:
    return Settings(
        database_url=os.getenv("DATABASE_URL", "sqlite:///./orders.db"),
        chaos_token=os.getenv("CHAOS_TOKEN", ""),
        service_name=os.getenv("SERVICE_NAME", "orders"),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )


settings = load_settings()
