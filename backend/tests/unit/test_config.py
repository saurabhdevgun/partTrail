import base64

import pytest
from pydantic import ValidationError

from app.core.config import DEV_DATABASE_URL, Environment, Settings, get_settings

pytestmark = pytest.mark.unit

PROD_DB = "postgresql+psycopg://u:p@db.example.com:5432/parttrail?sslmode=require"
PROD_KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()
PROD_KEM = base64.urlsafe_b64encode(bytes(range(64))).decode()
PROD_AUDIT = base64.urlsafe_b64encode(bytes(range(1, 33))).decode()
PROD_LOGINS = base64.urlsafe_b64encode(bytes(range(2, 34))).decode()


def prod(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "production",
        "database_url": PROD_DB,
        "data_key": PROD_KEY,
        "kem_seed": PROD_KEM,
        "audit_signing_seed": PROD_AUDIT,
        "db_login_key": PROD_LOGINS,
        "embedding_model_dir": "/models/minilm",
        "qbo_client_id": "client",
        "qbo_client_secret": "secret",
        "client_ip_header": "do-connecting-ip",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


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


@pytest.mark.parametrize("domain", ["https://parttrail.app", "not a domain", "intranet", ""])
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
            prod(log_level="DEBUG")

    def test_production_requires_a_real_data_key(self) -> None:
        with pytest.raises(ValidationError, match="PARTTRAIL_DATA_KEY"):
            Settings(environment="production", database_url=PROD_DB)

    @pytest.mark.parametrize(
        ("field", "env"),
        [
            ("kem_seed", "PARTTRAIL_KEM_SEED"),
            ("audit_signing_seed", "PARTTRAIL_AUDIT_SIGNING_SEED"),
            ("db_login_key", "PARTTRAIL_DB_LOGIN_KEY"),
        ],
    )
    def test_production_requires_real_pq_seeds(self, field: str, env: str) -> None:
        defaults = Settings()
        with pytest.raises(ValidationError, match=env):
            prod(**{field: getattr(defaults, field).get_secret_value()})

    def test_production_needs_the_question_filter_model(self) -> None:
        with pytest.raises(ValidationError, match="PARTTRAIL_EMBEDDING_MODEL_DIR"):
            prod(embedding_model_dir="")

    def test_production_needs_the_edge_address_header(self) -> None:
        with pytest.raises(ValidationError, match="PARTTRAIL_CLIENT_IP_HEADER"):
            prod(client_ip_header="")

    def test_production_refuses_localhost(self) -> None:
        with pytest.raises(ValidationError, match="localhost"):
            prod(base_domain="localhost")

    @pytest.mark.parametrize("mode", ["require", "verify-full"])
    def test_valid_production_settings(self, mode: str) -> None:
        s = prod(database_url=PROD_DB.replace("require", mode))
        assert s.is_production is True


class TestCompanyDatabases:
    def test_admin_login_falls_back_to_the_platform_url_in_development(self) -> None:
        assert Settings().admin_url == DEV_DATABASE_URL
        s = Settings(admin_database_url="postgresql+psycopg://admin:x@db/platform")
        assert s.admin_url == "postgresql+psycopg://admin:x@db/platform"

    def test_ocr_languages_must_be_plain(self) -> None:
        assert Settings(ocr_languages="eng").ocr_languages == "eng"
        with pytest.raises(ValidationError, match="ocr_languages"):
            Settings(ocr_languages="eng; rm -rf /")

    def test_template_name_must_be_plain(self) -> None:
        assert Settings(company_template_db="parttrail_template").company_template_db
        with pytest.raises(ValidationError, match="company_template_db"):
            Settings(company_template_db='x"; DROP DATABASE y; --')

    def test_login_key_is_read_from_env(self) -> None:
        s = Settings.from_env(
            {"PARTTRAIL_DB_LOGIN_KEY": PROD_LOGINS, "PARTTRAIL_COMPANY_TEMPLATE_DB": "tpl"}
        )
        assert s.db_login_key_bytes == bytes(range(2, 34))
        assert s.company_template_db == "tpl"


class TestDataKey:
    def test_default_key_is_32_bytes(self) -> None:
        assert len(Settings().data_key_bytes) == 32

    def test_key_is_read_from_env(self) -> None:
        s = Settings.from_env({"PARTTRAIL_DATA_KEY": PROD_KEY})
        assert s.data_key_bytes == bytes(range(32))

    @pytest.mark.parametrize("key", ["not base64!!", base64.urlsafe_b64encode(b"short").decode()])
    def test_bad_keys_are_refused(self, key: str) -> None:
        with pytest.raises(ValidationError, match="data_key"):
            Settings(data_key=key)

    def test_seeds_have_the_right_lengths(self) -> None:
        s = Settings()
        assert len(s.kem_seed_bytes) == 64
        assert len(s.audit_signing_seed_bytes) == 32

    def test_wrong_length_seed_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="kem_seed must decode to exactly 64"):
            Settings(kem_seed=PROD_KEY)

    def test_key_never_appears_in_repr(self) -> None:
        assert PROD_KEY not in repr(Settings(data_key=PROD_KEY))


def test_localhost_allowed_for_development() -> None:
    assert Settings(base_domain="localhost").base_domain == "localhost"


def test_session_lengths_from_env_and_bounds() -> None:
    s = Settings.from_env({"PARTTRAIL_SESSION_IDLE_MINUTES": "45"})
    assert s.session_idle_minutes == 45
    with pytest.raises(ValidationError):
        Settings(session_idle_minutes=1)


def test_get_settings_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("PARTTRAIL_ENVIRONMENT", "test")
    first = get_settings()
    monkeypatch.setenv("PARTTRAIL_ENVIRONMENT", "development")
    assert get_settings() is first
    assert first.environment is Environment.TEST
    get_settings.cache_clear()


class TestQuickBooksSettings:
    def test_not_configured_by_default(self) -> None:
        assert Settings().qbo_configured is False
        assert Settings().qbo_environment == "sandbox"

    def test_read_from_env(self) -> None:
        s = Settings.from_env(
            {
                "PARTTRAIL_QBO_CLIENT_ID": "abc",
                "PARTTRAIL_QBO_CLIENT_SECRET": "shh",
                "PARTTRAIL_QBO_ENVIRONMENT": "production",
            }
        )
        assert s.qbo_configured
        assert s.qbo_environment == "production"
        assert "shh" not in repr(s)

    def test_callback_url_is_on_the_main_site(self) -> None:
        assert (
            Settings().qbo_callback_url
            == "https://parttrail.app/api/integrations/quickbooks/callback"
        )
        local = Settings(base_domain="localhost", public_port=8000)
        assert local.qbo_callback_url == (
            "http://localhost:8000/api/integrations/quickbooks/callback"
        )

    def test_callback_url_can_be_set_exactly(self) -> None:
        s = Settings(qbo_redirect_uri="https://example.com/cb")
        assert s.qbo_callback_url == "https://example.com/cb"

    def test_unknown_environment_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            Settings(qbo_environment="staging")  # type: ignore[arg-type]

    def test_production_needs_quickbooks_keys(self) -> None:
        with pytest.raises(ValidationError, match="QBO_CLIENT_ID"):
            prod(qbo_client_id="")

    def test_public_url_for_main_site_and_company(self) -> None:
        s = Settings()
        assert s.public_url() == "https://parttrail.app"
        assert s.public_url("acme") == "https://acme.parttrail.app"

    def test_public_url_over_wifi_for_phone_testing(self) -> None:
        s = Settings(base_domain="192-168-1-23.nip.io", public_port=5173, public_scheme="http")
        assert s.public_url("acme") == "http://acme.192-168-1-23.nip.io:5173"

    def test_production_refuses_plain_http_links(self) -> None:
        with pytest.raises(ValidationError, match="PUBLIC_SCHEME"):
            prod(public_scheme="http")
