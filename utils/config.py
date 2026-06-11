"""Application settings loaded from environment / .env.

Settings are validated on construction. ``apify_api_key`` is only required
when Apify is the chosen data source; since the fetcher falls back to direct
scraping, it is optional here but a warning is emitted when absent.
"""

from __future__ import annotations

import structlog
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = structlog.get_logger(__name__)


class Settings(BaseSettings):
    """Environment-backed configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Data source credentials
    # Apify is OPTIONAL and paid; when this is empty the fetcher uses the
    # free direct-scraping path instead.
    apify_api_key: str = ""
    proxy_url: str = ""

    # Storage + logging
    database_path: str = "./data/landcom.db"
    log_level: str = "INFO"

    # Optional location providers
    geocode_api_key: str = ""
    routing_api_key: str = ""

    # Tuning
    max_concurrent_requests: int = 10
    cache_ttl_hours: int = 1

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper = v.upper()
        if upper not in allowed:
            raise ValueError(
                f"log_level must be one of {sorted(allowed)}, got {v!r}"
            )
        return upper

    @field_validator("max_concurrent_requests", "cache_ttl_hours")
    @classmethod
    def _validate_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError("must be >= 1")
        return v

    @property
    def cache_ttl_seconds(self) -> int:
        return self.cache_ttl_hours * 3600

    @property
    def use_apify(self) -> bool:
        return bool(self.apify_api_key)


_settings: Settings | None = None


def get_settings() -> Settings:
    """Return cached Settings, loading and validating on first use."""
    global _settings
    if _settings is None:
        _settings = Settings()
        if not _settings.apify_api_key:
            logger.warning(
                "no_apify_key", note="falling back to direct scraping"
            )
    return _settings
