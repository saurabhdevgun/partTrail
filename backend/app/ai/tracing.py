"""Tracing model calls to Arize Phoenix (self-hosted, open source) with OpenTelemetry.

Off unless PARTTRAIL_PHOENIX_ENDPOINT is set. Spans use OpenInference names, so Phoenix shows
model, tokens, cost, latency and errors. Prompts and answers in traces are the *masked* text the
model saw, passed once more through the log redactor; secrets, card numbers and real names
never reach Phoenix.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import Span, Status, StatusCode, Tracer

from app.core.logs import Redactor

PROJECT = "parttrail"


def make_provider(endpoint: str, exporter: SpanExporter | None = None) -> TracerProvider | None:
    """A tracer provider sending to Phoenix, or None when tracing is off."""
    if exporter is None:
        if not endpoint:
            return None
        exporter = OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces")
    provider = TracerProvider(
        resource=Resource.create({"service.name": PROJECT, "openinference.project.name": PROJECT})
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    return provider


@dataclass
class LlmSpan:
    """What the gateway fills in as a call goes; a no-op when tracing is off."""

    span: Span | None
    redactor: Redactor

    def request(self, system: str, messages: list[tuple[str, str]]) -> None:
        if self.span is None:
            return
        attributes: dict[str, Any] = {
            "llm.input_messages.0.message.role": "system",
            "llm.input_messages.0.message.content": self.redactor.text(system),
        }
        for i, (role, content) in enumerate(messages, start=1):
            attributes[f"llm.input_messages.{i}.message.role"] = role
            attributes[f"llm.input_messages.{i}.message.content"] = self.redactor.text(content)
        last = messages[-1][1] if messages else ""
        attributes["input.value"] = self.redactor.text(last)
        self.span.set_attributes(attributes)

    def answer(self, text: str, input_tokens: int, output_tokens: int, cost: Decimal) -> None:
        if self.span is None:
            return
        self.span.set_attributes(
            {
                "output.value": self.redactor.text(text),
                "llm.output_messages.0.message.role": "assistant",
                "llm.output_messages.0.message.content": self.redactor.text(text),
                "llm.token_count.prompt": input_tokens,
                "llm.token_count.completion": output_tokens,
                "llm.token_count.total": input_tokens + output_tokens,
                "llm.cost.total": float(cost),
            }
        )

    def failed(self, kind: str, message: str) -> None:
        if self.span is None:
            return
        self.span.set_attribute("error.type", kind)
        self.span.set_status(Status(StatusCode.ERROR, message))


@contextmanager
def llm_span(
    tracer: Tracer | None,
    redactor: Redactor,
    *,
    provider: str,
    model: str,
    purpose: str,
    tenant_id: str,
) -> Iterator[LlmSpan]:
    if tracer is None:
        yield LlmSpan(None, redactor)
        return
    with tracer.start_as_current_span(f"llm.{purpose}") as span:
        span.set_attributes(
            {
                "openinference.span.kind": "LLM",
                "llm.provider": provider,
                "llm.system": provider,
                "llm.model_name": model,
                "metadata": json.dumps({"purpose": purpose, "tenant": tenant_id}),
            }
        )
        yield LlmSpan(span, redactor)
