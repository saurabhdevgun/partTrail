"""Application settings, read from PARTTRAIL_* environment variables.

Secrets are held as SecretStr so they never show up in logs, reprs or error pages.
Production refuses to start with unsafe values instead of silently running insecure.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
from collections.abc import Mapping
from enum import StrEnum
from functools import lru_cache
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app import __version__

ENV_PREFIX = "PARTTRAIL_"
DEV_DATABASE_URL = "postgresql+psycopg://parttrail:parttrail@localhost:5432/parttrail"
# Development-only key for sealing secrets at rest. Production refuses to start with it.
DEV_DATA_KEY = base64.urlsafe_b64encode(b"parttrail-dev-key-NOT-A-SECRET!!").decode()
# Development-only ML-KEM-768 seed (64 bytes) and audit signing seed (32 bytes).
DEV_KEM_SEED = base64.urlsafe_b64encode(hashlib.sha512(b"parttrail-dev-kem").digest()).decode()
DEV_AUDIT_SEED = base64.urlsafe_b64encode(hashlib.sha256(b"parttrail-dev-audit").digest()).decode()
# Development-only key the per-company database passwords are derived from.
DEV_DB_LOGIN_KEY = base64.urlsafe_b64encode(hashlib.sha256(b"parttrail-dev-db").digest()).decode()
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_DB_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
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
    # The platform database: the company directory only. Each company's data lives in its own
    # database on the same server (or the host recorded for it), reached with its own login.
    database_url: SecretStr = SecretStr(DEV_DATABASE_URL)
    # A login that may create databases and roles and run migrations. Used by operator commands
    # (create-company, migrate), never by the web app. Empty: database_url (development only).
    admin_database_url: SecretStr = SecretStr("")
    # Each company's database password is HMAC(db_login_key, its login name): nothing to store.
    db_login_key: SecretStr = SecretStr(DEV_DB_LOGIN_KEY)
    # A database kept migrated to the latest schema; new companies are copied from it, which
    # takes a fraction of a second. Empty: each new company is migrated from scratch.
    company_template_db: str = ""
    base_domain: str = "parttrail.app"
    allowed_origins: tuple[str, ...] = ()
    log_level: str = "INFO"
    # Root key (AES-256) for wrapping. In production this is replaced by a cloud KMS key.
    data_key: SecretStr = SecretStr(DEV_DATA_KEY)
    # ML-KEM-768 private key seed: second, post-quantum layer around every company's data key.
    kem_seed: SecretStr = SecretStr(DEV_KEM_SEED)
    # Seed for the ML-DSA-65 + Ed25519 keys that sign audit-log checkpoints.
    audit_signing_seed: SecretStr = SecretStr(DEV_AUDIT_SEED)
    session_idle_minutes: int = Field(default=30, ge=5, le=24 * 60)
    session_absolute_hours: int = Field(default=12, ge=1, le=24 * 7)
    # Port the web app is served on, for links in emails and invites (local development only).
    public_port: int | None = Field(default=None, ge=1, le=65535)
    # http or https for those links. Empty: http for localhost, https otherwise. Set http to try
    # the app from a phone on the same Wi-Fi (docs/phone-testing.md); production is always https.
    public_scheme: Literal["http", "https"] | None = None
    # QuickBooks Online app keys (Intuit developer portal > Keys & credentials).
    qbo_client_id: str = ""
    qbo_client_secret: SecretStr = SecretStr("")
    qbo_environment: Literal["sandbox", "production"] = "sandbox"
    # Must exactly match a Redirect URI registered with Intuit. Default: <site>/api/...callback
    qbo_redirect_uri: str = ""
    # Webhooks > Verifier Token in the Intuit developer portal. Without it, webhooks are refused
    # and the 15-minute change sync alone keeps data current.
    qbo_webhook_verifier: SecretStr = SecretStr("")
    # PartTrail's own keys for each AI provider ("Both": companies may also bring their own).
    ai_anthropic_api_key: SecretStr = SecretStr("")
    ai_openai_api_key: SecretStr = SecretStr("")
    ai_google_api_key: SecretStr = SecretStr("")
    ai_xai_api_key: SecretStr = SecretStr("")
    # Self-hosted Arize Phoenix, e.g. http://phoenix:6006. Empty: no tracing.
    phoenix_endpoint: str = ""
    # Folder with the local embedding model (python -m app.cli download-model). Empty: the
    # question filter is off and every question goes to the AI router.
    embedding_model_dir: str = ""
    # Tesseract languages for reading photos and scans (installed language packs).
    ocr_languages: str = "eng+fra"
    # Failed sign-ins allowed from one address at one company in 10 minutes (0: no limit).
    sign_in_failures_per_address: int = 20
    # The header in which the hosting's edge puts the visitor's real address
    # (DigitalOcean App Platform: do-connecting-ip). Only trust a header the edge always
    # overwrites; empty: use the connection's own address (local development).
    client_ip_header: str = ""
    # The built web app (frontend/dist) to serve beside the API; empty: API only.
    frontend_dir: str = ""

    @field_validator("base_domain")
    @classmethod
    def _check_domain(cls, value: str) -> str:
        value = value.strip().lower()
        if value == "localhost":  # *.localhost subdomains work in browsers for development
            return value
        if "://" in value or not _DOMAIN_RE.match(value):
            raise ValueError("base_domain must be a bare domain such as parttrail.app")
        return value

    @field_validator("ocr_languages")
    @classmethod
    def _check_ocr_languages(cls, value: str) -> str:
        if not re.match(r"^[a-z_]{3,10}(\+[a-z_]{3,10}){0,4}$", value):
            raise ValueError("ocr_languages must look like eng+fra")
        return value

    @field_validator("company_template_db")
    @classmethod
    def _check_template(cls, value: str) -> str:
        if value and not _DB_NAME_RE.match(value):
            raise ValueError("company_template_db must be a plain lower-case database name")
        return value

    @field_validator("data_key", "kem_seed", "audit_signing_seed", "db_login_key")
    @classmethod
    def _check_key_material(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        sizes = {"data_key": 32, "kem_seed": 64, "audit_signing_seed": 32, "db_login_key": 32}
        expected = sizes[info.field_name or ""]
        try:
            raw = base64.urlsafe_b64decode(value.get_secret_value().encode())
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"{info.field_name} must be url-safe base64") from exc
        if len(raw) != expected:
            raise ValueError(f"{info.field_name} must decode to exactly {expected} bytes")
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
        if self.data_key.get_secret_value() == DEV_DATA_KEY:
            raise ValueError("production needs PARTTRAIL_DATA_KEY set")
        if self.kem_seed.get_secret_value() == DEV_KEM_SEED:
            raise ValueError("production needs PARTTRAIL_KEM_SEED set")
        if self.audit_signing_seed.get_secret_value() == DEV_AUDIT_SEED:
            raise ValueError("production needs PARTTRAIL_AUDIT_SIGNING_SEED set")
        if self.db_login_key.get_secret_value() == DEV_DB_LOGIN_KEY:
            raise ValueError("production needs PARTTRAIL_DB_LOGIN_KEY set")
        if self.base_domain == "localhost":
            raise ValueError("production cannot use localhost as base_domain")
        if self.public_scheme == "http":
            raise ValueError("production cannot use PARTTRAIL_PUBLIC_SCHEME=http")
        if not self.embedding_model_dir:
            raise ValueError("production needs PARTTRAIL_EMBEDDING_MODEL_DIR set")
        if not self.qbo_client_id or not self.qbo_client_secret.get_secret_value():
            raise ValueError("production needs PARTTRAIL_QBO_CLIENT_ID and _SECRET set")
        if not self.client_ip_header:
            raise ValueError(
                "production needs PARTTRAIL_CLIENT_IP_HEADER (do-connecting-ip on DigitalOcean)"
            )
        return self

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    def public_url(self, slug: str | None = None) -> str:
        """A company's web address (https://acme-trucks.parttrail.app), or the main site's."""
        scheme = self.public_scheme or ("http" if self.base_domain == "localhost" else "https")
        port = f":{self.public_port}" if self.public_port else ""
        host = f"{slug}.{self.base_domain}" if slug else self.base_domain
        return f"{scheme}://{host}{port}"

    @property
    def qbo_configured(self) -> bool:
        return bool(self.qbo_client_id and self.qbo_client_secret.get_secret_value())

    @property
    def qbo_callback_url(self) -> str:
        # Intuit needs one fixed redirect address, so it lands on the main site, not a company's.
        return self.qbo_redirect_uri or (
            f"{self.public_url()}/api/integrations/quickbooks/callback"
        )

    @property
    def data_key_bytes(self) -> bytes:
        return base64.urlsafe_b64decode(self.data_key.get_secret_value().encode())

    @property
    def admin_url(self) -> str:
        return self.admin_database_url.get_secret_value() or self.database_url.get_secret_value()

    @property
    def db_login_key_bytes(self) -> bytes:
        return base64.urlsafe_b64decode(self.db_login_key.get_secret_value().encode())

    @property
    def kem_seed_bytes(self) -> bytes:
        return base64.urlsafe_b64decode(self.kem_seed.get_secret_value().encode())

    @property
    def audit_signing_seed_bytes(self) -> bytes:
        return base64.urlsafe_b64decode(self.audit_signing_seed.get_secret_value().encode())

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build settings from PARTTRAIL_* variables (defaults fill the rest)."""
        source = os.environ if env is None else env
        values: dict[str, object] = {}
        for field in (
            "environment",
            "database_url",
            "admin_database_url",
            "db_login_key",
            "company_template_db",
            "base_domain",
            "log_level",
            "data_key",
            "kem_seed",
            "audit_signing_seed",
            "session_idle_minutes",
            "session_absolute_hours",
            "public_port",
            "public_scheme",
            "qbo_client_id",
            "qbo_client_secret",
            "qbo_environment",
            "qbo_redirect_uri",
            "qbo_webhook_verifier",
            "ai_anthropic_api_key",
            "ai_openai_api_key",
            "ai_google_api_key",
            "ai_xai_api_key",
            "phoenix_endpoint",
            "embedding_model_dir",
            "ocr_languages",
            "sign_in_failures_per_address",
            "client_ip_header",
            "frontend_dir",
        ):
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
