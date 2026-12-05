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


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(environment="test")))


@pytest.fixture
def prod_client() -> TestClient:
    return TestClient(create_app(Settings(environment="production", database_url=PROD_DB)))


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
    c = TestClient(app)
    ok = c.get("/api/health", headers={"Origin": "https://acme.parttrail.app"})
    assert ok.headers["access-control-allow-origin"] == "https://acme.parttrail.app"
    bad = c.get("/api/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in bad.headers
