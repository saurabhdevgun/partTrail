import asyncio
from typing import Any

import pytest

from app.core.security_headers import DEFAULT_HEADERS, SecurityHeadersMiddleware

pytestmark = pytest.mark.unit


def make_app(headers: list[tuple[bytes, bytes]] | None = None) -> Any:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": headers or []})
        await send({"type": "http.response.body", "body": b"ok"})

    return app


def run(app: Any, scope_type: str = "http") -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(app({"type": scope_type}, receive, send))
    return sent


def headers_of(messages: list[dict[str, Any]]) -> dict[bytes, bytes]:
    return dict(messages[0]["headers"])


def test_adds_every_default_header() -> None:
    got = headers_of(run(SecurityHeadersMiddleware(make_app())))
    for name, value in DEFAULT_HEADERS.items():
        assert got[name.encode()] == value.encode()


def test_blocks_framing_and_sniffing() -> None:
    got = headers_of(run(SecurityHeadersMiddleware(make_app())))
    assert got[b"x-frame-options"] == b"DENY"
    assert b"frame-ancestors 'none'" in got[b"content-security-policy"]
    assert got[b"x-content-type-options"] == b"nosniff"


def test_keeps_header_the_route_already_set() -> None:
    app = make_app([(b"Cache-Control", b"max-age=60")])
    messages = run(SecurityHeadersMiddleware(app))
    cache = [v for k, v in messages[0]["headers"] if k.lower() == b"cache-control"]
    assert cache == [b"max-age=60"]


def test_body_passes_through_unchanged() -> None:
    messages = run(SecurityHeadersMiddleware(make_app()))
    assert messages[1] == {"type": "http.response.body", "body": b"ok"}


def test_non_http_scopes_are_untouched() -> None:
    seen: list[str] = []

    async def lifespan_app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope["type"])
        await send({"type": "lifespan.startup.complete"})

    messages = run(SecurityHeadersMiddleware(lifespan_app), scope_type="lifespan")
    assert seen == ["lifespan"]
    assert messages == [{"type": "lifespan.startup.complete"}]


def test_custom_headers_override_defaults() -> None:
    got = headers_of(run(SecurityHeadersMiddleware(make_app(), headers={"X-Test": "1"})))
    assert got == {b"x-test": b"1"}
