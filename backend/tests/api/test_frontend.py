"""The built web app served beside the API, and the visitor's address taken from the edge."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

if not os.environ.get("CI"):
    pytest.importorskip("fastapi", reason="FastAPI not installed in this environment")

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.deps import client_ip  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

pytestmark = pytest.mark.api

SITE = "https://acme.parttrail.app"


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>PartTrail</title>")
    (tmp_path / "assets" / "index-3f9a.js").write_text("console.log(1)")
    (tmp_path / "privacy.html").write_text("<h1>Privacy</h1>")
    (tmp_path.parent / "secret.txt").write_text("outside")
    return tmp_path


def site(dist: Path) -> TestClient:
    return TestClient(
        create_app(Settings(environment="test", frontend_dir=str(dist))), base_url=SITE
    )


def test_pages_files_and_cache_rules(dist: Path) -> None:
    c = site(dist)
    page = c.get("/customers/123")  # any screen: the app's own router shows it
    assert page.status_code == 200 and "<title>PartTrail</title>" in page.text
    assert page.headers["cache-control"] == "no-cache"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert c.get("/").text == page.text
    asset = c.get("/assets/index-3f9a.js")
    assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert c.get("/privacy.html").headers["cache-control"] == "public, max-age=3600"
    assert c.get("/index.html").headers["cache-control"] == "no-cache"


def test_the_api_and_files_outside_stay_out_of_reach(dist: Path) -> None:
    c = site(dist)
    assert c.get("/api/nope").json() == {"detail": "Not Found"}
    assert c.get("/api").status_code == 404
    assert c.get("/api/health").json() == {"status": "ok"}  # real routes still win
    for sneaky in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt"):
        r = c.get(sneaky)
        assert "outside" not in r.text
    assert c.get("/", headers={"host": "evil.example.com"}).status_code == 400


def test_a_missing_build_is_caught_at_start(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no index.html"):
        create_app(Settings(environment="test", frontend_dir=str(tmp_path)))


def test_the_address_comes_from_the_edge_only_when_configured() -> None:
    def ip(header: str, headers: dict[str, str], host: str = "10.0.0.5") -> str | None:
        app = FastAPI()
        app.state.settings = Settings(environment="test", client_ip_header=header)
        scope = {
            "type": "http",
            "app": app,
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
            "client": (host, 1234),
        }
        return client_ip(Request(scope))

    edge = {"do-connecting-ip": "203.0.113.9", "cf-connecting-ip": "198.51.100.1"}
    assert ip("do-connecting-ip", edge) == "203.0.113.9"
    assert ip("", edge) == "10.0.0.5"  # no header trusted unless configured: no forging
    assert ip("do-connecting-ip", {}) == "10.0.0.5"
    assert ip("do-connecting-ip", {"do-connecting-ip": "not an address"}) is None
