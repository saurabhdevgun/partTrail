"""Request logging: ids, one line per request, no query strings, masked errors."""

import io
import json
import logging
import os

import pytest

if not os.environ.get("CI"):
    pytest.importorskip("fastapi", reason="FastAPI not installed in this environment")

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

pytestmark = pytest.mark.api


@pytest.fixture
def logged() -> tuple[TestClient, io.StringIO]:
    app = create_app(Settings(environment="test"))

    @app.get("/api/boom")
    def boom() -> None:
        raise RuntimeError("database said no for sam@example.com card 4111111111111111")

    buffer = io.StringIO()
    handler = next(h for h in logging.getLogger().handlers if h.get_name() == "parttrail")
    handler.setStream(buffer)  # type: ignore[attr-defined]
    return TestClient(app, base_url="https://acme.parttrail.app"), buffer


def lines(buffer: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(x) for x in buffer.getvalue().splitlines() if x.strip()]


def test_every_response_has_a_request_id(logged: tuple[TestClient, io.StringIO]) -> None:
    client, _ = logged
    first = client.get("/api/health").headers["x-request-id"]
    second = client.get("/api/health").headers["x-request-id"]
    assert len(first) == 16
    assert first != second


def test_a_valid_incoming_request_id_is_kept(logged: tuple[TestClient, io.StringIO]) -> None:
    client, _ = logged
    r = client.get("/api/health", headers={"X-Request-ID": "edge-abc-12345"})
    assert r.headers["x-request-id"] == "edge-abc-12345"
    bad = client.get("/api/health", headers={"X-Request-ID": "<script>"})
    assert bad.headers["x-request-id"] != "<script>"


def test_one_line_per_request_without_query_string(
    logged: tuple[TestClient, io.StringIO],
) -> None:
    client, buffer = logged
    r = client.get("/api/health?code=secret-one-time-code&state=xyz")
    line = [x for x in lines(buffer) if x["event"] == "http.request"][-1]
    assert line["path"] == "/api/health"
    assert line["status"] == 200
    assert line["method"] == "GET"
    assert line["tenant"] == "acme"
    assert line["request_id"] == r.headers["x-request-id"]
    assert isinstance(line["duration_ms"], float)
    assert "secret-one-time-code" not in buffer.getvalue()


def test_crashes_are_logged_masked_and_answered_politely(
    logged: tuple[TestClient, io.StringIO],
) -> None:
    client, buffer = logged
    r = client.get("/api/boom")
    assert r.status_code == 500
    assert r.json()["request_id"] == r.headers["x-request-id"]
    assert "database" not in r.text  # no internals shown to the user
    error = next(x for x in lines(buffer) if x["event"] == "http.error")
    assert "RuntimeError" in str(error["error"])
    out = buffer.getvalue()
    assert "example.com" not in out
    assert "4111111111111111" not in out
    assert [x["status"] for x in lines(buffer) if x["event"] == "http.request"] == [500]
