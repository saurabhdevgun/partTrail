"""A fake AI provider for DB tests: answers in each provider's format, from a script."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from app.ai import gateway as ai


class FakeModels:
    """Answers like each provider does, and remembers what it was sent."""

    def __init__(self) -> None:
        self.reply = "OK"
        self.replies: list[str] = []  # answered first, in order; then `reply` every time
        self.status = 200
        self.requests: list[httpx.Request] = []

    def body(self, index: int = -1) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.requests[index].content)
        return data

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status)
        text = self.replies.pop(0) if self.replies else self.reply
        host = request.url.host
        if host == "api.anthropic.com":
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": text}],
                    "usage": {"input_tokens": 1000, "output_tokens": 100},
                },
            )
        if host.startswith("generativelanguage"):
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": text}]}}],
                    "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": text}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            },
        )


@pytest.fixture
def models(app: FastAPI) -> Iterator[FakeModels]:
    fake = FakeModels()
    gateway: ai.Gateway = app.state.ai
    saved = (gateway.http, gateway.settings, gateway.tracer)
    gateway.http = httpx.Client(transport=httpx.MockTransport(fake.handle))
    gateway.settings = gateway.settings.model_copy(
        update={"ai_anthropic_api_key": SecretStr("platform-key")}
    )
    yield fake
    gateway.http, gateway.settings, gateway.tracer = saved


@pytest.fixture
def spans(app: FastAPI) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app.state.ai.tracer = provider.get_tracer("test")
    return exporter
