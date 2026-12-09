import base64
import os

import pytest

# Locally the API tests skip if FastAPI is missing; in CI a missing FastAPI must fail.
if not os.environ.get("CI"):
    pytest.importorskip("fastapi", reason="FastAPI not installed in this environment")

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

pytestmark = pytest.mark.api

PROD_DB = "postgresql+psycopg://u:p@db.example.com/parttrail?sslmode=require"
PROD_KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()  # fake keys for tests
PROD_KEM = base64.urlsafe_b64encode(bytes(range(64))).decode()
PROD_AUDIT = base64.urlsafe_b64encode(bytes(range(1, 33))).decode()


SITE = "https://parttrail.app"


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(environment="test")), base_url=SITE)


@pytest.fixture
def prod_client() -> TestClient:
    settings = Settings(
        environment="production",
        database_url=PROD_DB,
        data_key=PROD_KEY,
        kem_seed=PROD_KEM,
        audit_signing_seed=PROD_AUDIT,
        db_login_key=PROD_AUDIT,
        # Loads the real model: CI downloads it (see .github/workflows/ci.yml).
        embedding_model_dir=os.environ.get("PARTTRAIL_EMBEDDING_MODEL_DIR", "/missing"),
        qbo_client_id="client",
        qbo_client_secret="secret",
        client_ip_header="do-connecting-ip",
    )
    return TestClient(create_app(settings), base_url=SITE)


def test_health_ok(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_version_reports_environment(client: TestClient) -> None:
    r = client.get("/api/version")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "PartTrail"
    assert body["environment"] == "test"
    assert body["version"]


def test_security_headers_on_api_responses(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "max-age=" in r.headers["strict-transport-security"]


def test_security_headers_on_404(client: TestClient) -> None:
    r = client.get("/api/does-not-exist")
    assert r.status_code == 404
    assert r.headers["x-frame-options"] == "DENY"


def test_health_rejects_wrong_method(client: TestClient) -> None:
    assert client.post("/api/health").status_code == 405


def test_docs_available_outside_production(client: TestClient) -> None:
    assert client.get("/api/openapi.json").status_code == 200


def test_docs_hidden_in_production(prod_client: TestClient) -> None:
    assert prod_client.get("/api/docs").status_code == 404
    assert prod_client.get("/api/openapi.json").status_code == 404


def test_cors_only_for_listed_origins() -> None:
    app = create_app(Settings(environment="test", allowed_origins=("https://acme.parttrail.app",)))
    c = TestClient(app, base_url=SITE)
    ok = c.get("/api/health", headers={"Origin": "https://acme.parttrail.app"})
    assert ok.headers["access-control-allow-origin"] == "https://acme.parttrail.app"
    bad = c.get("/api/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in bad.headers


@pytest.mark.parametrize("host", ["evil.example.com", "parttrail.app.evil.com", "testserver"])
def test_unknown_hosts_are_refused(host: str) -> None:
    c = TestClient(create_app(Settings(environment="test")), base_url=f"https://{host}")
    r = c.get("/api/version")
    assert r.status_code == 400
    assert r.headers["x-frame-options"] == "DENY"


def test_quickbooks_callback_on_localhost_while_testing_from_a_phone() -> None:
    # Served on a nip.io name for a phone, but Intuit's sandbox only returns to localhost.
    callback = "/api/integrations/quickbooks/callback"
    phone = Settings(environment="development", base_domain="192-168-1-23.nip.io")
    c = TestClient(create_app(phone), base_url="http://localhost:8000")
    r = c.get(callback, params={"state": "not-a-state"})
    assert r.json()["detail"] == "This QuickBooks link is not valid."  # past the host check
    assert c.get("/api/version").status_code == 400  # nothing else on localhost
    for env in ("test", "production"):  # only ever in development
        other = Settings(environment="test", base_domain="parttrail.app")
        if env == "production":
            other = other.model_copy(update={"environment": "production"})
        r = TestClient(create_app(other), base_url="http://localhost:8000").get(callback)
        assert r.json() == {"detail": "Unknown host."}


def test_health_answers_on_any_host() -> None:
    c = TestClient(create_app(Settings(environment="test")), base_url="http://10.0.0.5:8080")
    assert c.get("/api/health").status_code == 200


def test_company_pages_need_a_company_address(client: TestClient) -> None:
    # The bare domain is the public site: there is no company to sign in to.
    r = client.post("/api/auth/login", json={"email": "a@b.co", "password": "x"})
    assert r.status_code == 404


def test_development_uses_plain_cookie_names() -> None:
    from app.api.deps import cookie_names

    dev = cookie_names(Settings(environment="development"))
    assert (dev.session, dev.csrf, dev.secure) == ("pt_session", "pt_csrf", False)
    live = cookie_names(Settings(environment="test"))
    assert (live.session, live.secure) == ("__Host-pt_session", True)


def test_tenant_lookup_refuses_unknown_hosts_on_its_own() -> None:
    # The host middleware already blocks these; this checks the second line of defence.
    from fastapi import HTTPException
    from starlette.requests import Request

    from app.api.deps import get_tenant

    request = Request({"type": "http", "headers": [(b"host", b"evil.example.com")]})
    with pytest.raises(HTTPException) as caught:
        get_tenant(request, Settings(environment="test"), directory=None)  # type: ignore[arg-type]
    assert caught.value.status_code == 400


def test_quickbooks_needs_server_keys() -> None:
    from fastapi import HTTPException

    from app.api.quickbooks import get_oauth

    with pytest.raises(HTTPException) as caught:
        get_oauth(Settings(environment="test"), http=None)  # type: ignore[arg-type]
    assert caught.value.status_code == 503


def test_shutdown_closes_connections() -> None:
    app = create_app(Settings(environment="test"))
    with TestClient(app, base_url=SITE) as c:
        assert c.get("/api/health").status_code == 200
    assert app.state.http.is_closed


def test_shutdown_flushes_traces() -> None:
    app = create_app(Settings(environment="test", phoenix_endpoint="http://127.0.0.1:9/"))
    provider = app.state.tracer_provider
    assert provider is not None
    with TestClient(app, base_url=SITE) as c:
        assert c.get("/api/health").status_code == 200
    assert app.state.ai_http.is_closed
    # A second shutdown is a no-op once the first has run.
    provider.shutdown()
