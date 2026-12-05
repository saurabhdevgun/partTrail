"""Application settings, read from PARTTRAIL_* environment variables.

Secrets are held as SecretStr so they never show up in logs, reprs or error pages.
Production refuses to start with unsafe values instead of silently running insecure.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from enum import StrEnum
from functools import lru_cache

from pydantic import BaseModel, ConfigDict, SecretStr, field_validator, model_validator

from app import __version__

ENV_PREFIX = "PARTTRAIL_"
DEV_DATABASE_URL = "postgresql+psycopg://parttrail:parttrail@localhost:5432/parttrail"
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: Environment = Environment.DEVELOPMENT
    app_name: str = "PartTrail"
    version: str = __version__
    database_url: SecretStr = SecretStr(DEV_DATABASE_URL)
    base_domain: str = "parttrail.app"
    allowed_origins: tuple[str, ...] = ()
    log_level: str = "INFO"

    @field_validator("base_domain")
    @classmethod
    def _check_domain(cls, value: str) -> str:
        value = value.strip().lower()
        if "://" in value or not _DOMAIN_RE.match(value):
            raise ValueError("base_domain must be a bare domain such as parttrail.app")
        return value

    @field_validator("log_level")
    @classmethod
    def _check_log_level(cls, value: str) -> str:
        value = value.strip().upper()
        if value not in LOG_LEVELS:
            raise ValueError(f"log_level must be one of {sorted(LOG_LEVELS)}")
        return value

    @field_validator("allowed_origins")
    @classmethod
    def _check_origins(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for origin in value:
            if origin == "*":
                raise ValueError("wildcard CORS origin is not allowed")
            if not origin.startswith(("https://", "http://localhost", "http://127.0.0.1")):
                raise ValueError(f"origin must use https: {origin}")
        return value

    @model_validator(mode="after")
    def _production_safety(self) -> Settings:
        if self.environment is not Environment.PRODUCTION:
            return self
        url = self.database_url.get_secret_value()
        if url == DEV_DATABASE_URL:
            raise ValueError("production needs PARTTRAIL_DATABASE_URL set")
        if "sslmode=require" not in url and "sslmode=verify-full" not in url:
            raise ValueError("production database_url must use sslmode=require or verify-full")
        if self.log_level == "DEBUG":
            raise ValueError("DEBUG logging is not allowed in production")
        return self

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build settings from PARTTRAIL_* variables (defaults fill the rest)."""
        source = os.environ if env is None else env
        values: dict[str, object] = {}
        for field in ("environment", "database_url", "base_domain", "log_level"):
            raw = source.get(f"{ENV_PREFIX}{field.upper()}")
            if raw is not None and raw.strip():
                values[field] = raw.strip()
        origins = source.get(f"{ENV_PREFIX}ALLOWED_ORIGINS", "")
        if origins.strip():
            values["allowed_origins"] = tuple(o.strip() for o in origins.split(",") if o.strip())
        return cls.model_validate(values)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
