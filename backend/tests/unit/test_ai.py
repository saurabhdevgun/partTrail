"""The AI layer without a database: provider calls, masking, prices and tracing."""

from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Any

import pytest

if not os.environ.get("CI"):
    pytest.importorskip("httpx", reason="httpx not installed")
    pytest.importorskip("opentelemetry.sdk", reason="opentelemetry not installed")

import httpx  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (  # noqa: E402
    InMemorySpanExporter,
)
from opentelemetry.trace import StatusCode  # noqa: E402

from app.ai import catalogue, providers, tracing  # noqa: E402
from app.ai.privacy import Masker, luhn_ok  # noqa: E402
from app.ai.providers import Message, ProviderError, Request  # noqa: E402
from app.core.logs import Redactor  # noqa: E402

pytestmark = pytest.mark.unit

REQUEST = Request(
    model="m-1",
    system="Be brief.",
    messages=(Message("user", "Hi"), Message("assistant", "Hello"), Message("user", "Total?")),
    max_tokens=50,
)

ANSWERS: dict[str, dict[str, Any]] = {
    "anthropic": {
        "content": [
            {"type": "text", "text": "4"},
            {"type": "tool_use"},
            {"type": "text", "text": "2"},
        ],
        "usage": {"input_tokens": 10, "output_tokens": 2},
    },
    "openai": {
        "choices": [{"message": {"content": "42"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
    },
    "xai": {
        "choices": [{"message": {"content": "42"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
    },
    "google": {
        "candidates": [
            {"content": {"parts": [{"text": "thinking", "thought": True}, {"text": "42"}, "x"]}}
        ],
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 1,
            "thoughtsTokenCount": 1,
        },
    },
}


def client(responses: list[httpx.Response | Exception], seen: list[httpx.Request]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    return httpx.Client(transport=httpx.MockTransport(handler))


class TestProviders:
    @pytest.mark.parametrize("provider", catalogue.PROVIDERS)
    def test_each_provider(self, provider: catalogue.Provider) -> None:
        seen: list[httpx.Request] = []
        http = client([httpx.Response(200, json=ANSWERS[provider])], seen)
        completion = providers.call(http, provider, REQUEST, "secret-key")
        assert completion == providers.Completion("42", 10, 2)
        body = json.loads(seen[0].content)
        headers = seen[0].headers
        if provider == "anthropic":
            assert headers["x-api-key"] == "secret-key"
            assert body["system"] == "Be brief." and body["max_tokens"] == 50
            assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
        elif provider == "google":
            assert headers["x-goog-api-key"] == "secret-key"
            assert seen[0].url.path.endswith("/models/m-1:generateContent")
            assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
            assert body["generationConfig"] == {"maxOutputTokens": 50}
        else:
            assert headers["authorization"] == "Bearer secret-key"
            assert body["messages"][0] == {"role": "system", "content": "Be brief."}
            limit = "max_completion_tokens" if provider == "openai" else "max_tokens"
            assert body[limit] == 50 and "temperature" not in body

    @pytest.mark.parametrize("provider", catalogue.PROVIDERS)
    def test_json_mode(self, provider: catalogue.Provider) -> None:
        url, _, body = providers.build(
            provider, Request("m", "S", (Message("user", "x"),), json=True), "k"
        )
        assert url.startswith("https://")
        if provider == "anthropic":
            assert "one JSON object" in body["system"]
        elif provider == "google":
            assert body["generationConfig"]["responseMimeType"] == "application/json"
        else:
            assert body["response_format"] == {"type": "json_object"}

    @pytest.mark.parametrize("provider", catalogue.PROVIDERS)
    def test_odd_answers_become_empty(self, provider: catalogue.Provider) -> None:
        for data in (
            {},
            {"content": "x", "choices": "x", "candidates": "x", "usage": "x", "usageMetadata": 5},
            {"choices": [{"message": "x"}], "candidates": [{"content": "x"}]},
            {"choices": [{"message": {"content": 5}}], "candidates": [{"content": {"parts": 5}}]},
        ):
            assert providers.read(provider, data) == providers.Completion("", 0, 0)
        assert providers.read(provider, {"usage": {"input_tokens": -1}}).input_tokens == 0

    def test_retries_once_when_busy(self) -> None:
        seen: list[httpx.Request] = []
        waits: list[float] = []
        http = client(
            [
                httpx.Response(429, headers={"retry-after": "3"}),
                httpx.Response(200, json=ANSWERS["openai"]),
            ],
            seen,
        )
        assert providers.call(http, "openai", REQUEST, "k", sleep=waits.append).text == "42"
        assert waits == [3.0] and len(seen) == 2

    def test_waits_at_most_ten_seconds_or_two_by_default(self) -> None:
        assert providers._wait("60") == 10.0
        assert providers._wait("") == 2.0
        assert providers._wait("soon") == 2.0

    @pytest.mark.parametrize(
        ("responses", "kind", "status"),
        [
            ([httpx.Response(401)], "auth", 401),
            ([httpx.Response(403)], "auth", 403),
            ([httpx.Response(429), httpx.Response(429)], "rate_limited", 429),
            ([httpx.Response(503), httpx.Response(500)], "unavailable", 500),
            ([httpx.Response(400, json={"error": "secret-key echoed"})], "refused", 400),
            ([httpx.Response(200, content=b"not json")], "bad_answer", None),
            ([httpx.Response(200, json=[1, 2])], "bad_answer", None),
            ([httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow")], "unavailable", None),
            ([httpx.ConnectError("down")], "unavailable", None),
        ],
    )
    def test_failures(self, responses: list[Any], kind: str, status: int | None) -> None:
        http = client(responses, [])
        with pytest.raises(ProviderError) as caught:
            providers.call(http, "anthropic", REQUEST, "secret-key", sleep=lambda _s: None)
        assert caught.value.kind == kind
        assert caught.value.status == status
        assert "secret-key" not in caught.value.message

    def test_recovers_from_one_timeout(self) -> None:
        http = client([httpx.ReadTimeout("slow"), httpx.Response(200, json=ANSWERS["xai"])], [])
        assert providers.call(http, "xai", REQUEST, "k").text == "42"


class TestCatalogue:
    def test_cost(self) -> None:
        assert catalogue.cost("claude-sonnet-5-5", 1_000_000, 100_000) == Decimal("3.000000")
        assert catalogue.cost("unknown", 10, 10) == Decimal(0)

    def test_every_provider_has_a_default_model(self) -> None:
        for provider in catalogue.PROVIDERS:
            assert catalogue.BY_ID[catalogue.DEFAULT_MODEL[provider]].provider == provider


class TestMasker:
    def test_masks_and_restores(self) -> None:
        masker = Masker(
            [
                ("customer", "Ridgeway Haulage"),
                ("customer", "Ridgeway Haulage Ltd"),
                ("vendor", "Fleetline  Supply"),
                ("customer", "R"),
                ("customer", "Ridgeway Haulage"),
            ]
        )
        original = (
            "Ridgeway Haulage Ltd (ap@ridgewayhaul.ca, (905) 555-0142) owes $6,120 and "
            "RIDGEWAY HAULAGE paid by 4111 1111 1111 1111, SIN 130 692 544. "
            "BC-3030 x2 on 2026-11-28, INV-2041, order 1234567890123. "
            "Call 905.555.0142 or Fleetline Supply. Ridgeway Haulagex is someone else."
        )
        masked = masker.mask(original)
        for secret in ("Ridgeway", "ridgewayhaul", "555", "4111", "130 692", "Fleetline"):
            assert secret not in masked.replace("Ridgeway Haulagex", "")
        assert "[CUSTOMER_1] ([EMAIL_1], [PHONE_1])" in masked
        assert "[CUSTOMER_2] paid by [CARD], SIN [SIN]" in masked
        assert "Call [PHONE_1] or [VENDOR_1]" in masked
        assert "BC-3030 x2 on 2026-11-28, INV-2041, order 1234567890123" in masked
        assert "Ridgeway Haulagex" in masked
        restored = masker.unmask(masked)
        assert restored.startswith("Ridgeway Haulage Ltd (ap@ridgewayhaul.ca, (905) 555-0142)")
        assert "[CARD]" in restored and "[SIN]" in restored
        assert masker.unmask("[CUSTOMER_9] and [PHONE_1]") == "[CUSTOMER_9] and (905) 555-0142"

    def test_numbers_that_are_not_cards_or_sins(self) -> None:
        masker = Masker()
        assert masker.mask("SIN 046 454 286, 811 111 112") == "SIN 046 454 286, 811 111 112"
        assert masker.mask("ref 123 456 789") == "ref 123 456 789"

    def test_luhn(self) -> None:
        assert luhn_ok("4111111111111111") and luhn_ok("130692544")
        assert not luhn_ok("4111111111111112")


class TestTracing:
    def setup_method(self) -> None:
        self.exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.tracer = provider.get_tracer("test")
        self.redactor = Redactor(b"k" * 32)

    def test_records_a_call_with_text_redacted(self) -> None:
        with tracing.llm_span(
            self.tracer,
            self.redactor,
            provider="anthropic",
            model="m",
            purpose="ask",
            tenant_id="t-1",
        ) as span:
            span.request("System", [("user", "mail bob@example.com"), ("assistant", "ok")])
            span.answer("Bearer abc.def.ghi done", 10, 2, Decimal("0.0001"))
        (recorded,) = self.exporter.get_finished_spans()
        attrs = dict(recorded.attributes or {})
        assert recorded.name == "llm.ask"
        assert attrs["openinference.span.kind"] == "LLM"
        assert attrs["llm.model_name"] == "m" and attrs["llm.provider"] == "anthropic"
        assert attrs["llm.token_count.total"] == 12
        assert attrs["llm.cost.total"] == pytest.approx(0.0001)
        assert "bob@example.com" not in json.dumps(attrs)
        assert "abc.def.ghi" not in str(attrs["output.value"])
        assert attrs["input.value"] == attrs["llm.input_messages.2.message.content"] == "ok"
        assert json.loads(str(attrs["metadata"])) == {"purpose": "ask", "tenant": "t-1"}

    def test_records_a_failure(self) -> None:
        with tracing.llm_span(
            self.tracer, self.redactor, provider="xai", model="m", purpose="ask", tenant_id="t"
        ) as span:
            span.request("S", [])
            span.failed("auth", "refused")
        (recorded,) = self.exporter.get_finished_spans()
        assert recorded.status.status_code is StatusCode.ERROR
        assert dict(recorded.attributes or {})["input.value"] == ""

    def test_off_without_a_tracer(self) -> None:
        with tracing.llm_span(
            None, self.redactor, provider="x", model="m", purpose="p", tenant_id="t"
        ) as span:
            span.request("S", [("user", "x")])
            span.answer("y", 1, 1, Decimal(0))
            span.failed("k", "m")
        assert self.exporter.get_finished_spans() == ()

    def test_provider_setup(self) -> None:
        assert tracing.make_provider("") is None
        to_phoenix = tracing.make_provider("http://phoenix:6006/")
        assert to_phoenix is not None
        to_phoenix.shutdown()
        in_memory = tracing.make_provider("", InMemorySpanExporter())
        assert in_memory is not None
        in_memory.shutdown()
