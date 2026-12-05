import pytest
from pydantic import ValidationError

from app.core.config import DEV_DATABASE_URL, Environment, Settings, get_settings

pytestmark = pytest.mark.unit

PROD_DB = "postgresql+psycopg://u:p@db.example.com:5432/parttrail?sslmode=require"


def test_defaults_are_development() -> None:
    s = Settings()
    assert s.environment is Environment.DEVELOPMENT
    assert s.is_production is False
    assert s.base_domain == "parttrail.app"
    assert s.database_url.get_secret_value() == DEV_DATABASE_URL


def test_from_env_reads_prefixed_variables() -> None:
    s = Settings.from_env(
        {
            "PARTTRAIL_ENVIRONMENT": "test",
            "PARTTRAIL_BASE_DOMAIN": "  Example.COM ",
            "PARTTRAIL_LOG_LEVEL": "warning",
            "PARTTRAIL_ALLOWED_ORIGINS": "https://a.example.com, https://b.example.com,",
            "UNRELATED": "ignored",
        }
    )
    assert s.environment is Environment.TEST
    assert s.base_domain == "example.com"
    assert s.log_level == "WARNING"
    assert s.allowed_origins == ("https://a.example.com", "https://b.example.com")


def test_from_env_ignores_blank_values() -> None:
    s = Settings.from_env({"PARTTRAIL_BASE_DOMAIN": "   ", "PARTTRAIL_ALLOWED_ORIGINS": " "})
    assert s.base_domain == "parttrail.app"
    assert s.allowed_origins == ()


def test_secret_never_appears_in_repr() -> None:
    s = Settings(database_url="postgresql://user:hunter2@host/db")
    assert "hunter2" not in repr(s)
    assert "hunter2" not in str(s.model_dump())


@pytest.mark.parametrize("domain", ["https://parttrail.app", "not a domain", "localhost", ""])
def test_rejects_bad_base_domain(domain: str) -> None:
    with pytest.raises(ValidationError):
        Settings(base_domain=domain)


def test_rejects_unknown_log_level() -> None:
    with pytest.raises(ValidationError):
        Settings(log_level="LOUD")


@pytest.mark.parametrize("origin", ["*", "http://evil.example.com", "ftp://x.example.com"])
def test_rejects_unsafe_cors_origins(origin: str) -> None:
    with pytest.raises(ValidationError):
        Settings(allowed_origins=(origin,))


def test_allows_localhost_origin_for_development() -> None:
    s = Settings(allowed_origins=("http://localhost:5173",))
    assert s.allowed_origins == ("http://localhost:5173",)


def test_settings_are_immutable() -> None:
    s = Settings()
    with pytest.raises(ValidationError):
        s.app_name = "Changed"  # type: ignore[misc]


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(debug=True)  # type: ignore[call-arg]


class TestProductionSafety:
    def test_production_requires_real_database_url(self) -> None:
        with pytest.raises(ValidationError, match="PARTTRAIL_DATABASE_URL"):
            Settings(environment="production")

    def test_production_requires_tls_to_database(self) -> None:
        with pytest.raises(ValidationError, match="sslmode"):
            Settings(environment="production", database_url="postgresql://u:p@db/x")

    def test_production_forbids_debug_logging(self) -> None:
        with pytest.raises(ValidationError, match="DEBUG"):
            Settings(environment="production", database_url=PROD_DB, log_level="DEBUG")

    @pytest.mark.parametrize("mode", ["require", "verify-full"])
    def test_valid_production_settings(self, mode: str) -> None:
        url = PROD_DB.replace("require", mode)
        s = Settings(environment="production", database_url=url)
        assert s.is_production is True


def test_get_settings_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("PARTTRAIL_ENVIRONMENT", "test")
    first = get_settings()
    monkeypatch.setenv("PARTTRAIL_ENVIRONMENT", "development")
    assert get_settings() is first
    assert first.environment is Environment.TEST
    get_settings.cache_clear()
