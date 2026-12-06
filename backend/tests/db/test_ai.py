"""AI settings and the model gateway, with the model providers faked."""

from __future__ import annotations

import json
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr
from sqlalchemy import Engine, text

from app.ai import gateway as ai
from app.ai.privacy import Masker
from app.ai.providers import Message, ProviderError
from app.cli import main as cli_main
from app.db.session import tenant_transaction

from .helpers import DB_URL, Company, SignedIn, invite_and_join, login_ok, owner_with_2fa

pytestmark = pytest.mark.db

SETTINGS = "/api/ai/settings"


class FakeModels:
    """Answers like each provider does, and remembers what it was sent."""

    def __init__(self) -> None:
        self.reply = "OK"
        self.status = 200
        self.requests: list[httpx.Request] = []

    def body(self, index: int = -1) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.requests[index].content)
        return data

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status)
        host = request.url.host
        if host == "api.anthropic.com":
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": self.reply}],
                    "usage": {"input_tokens": 1000, "output_tokens": 100},
                },
            )
        if host.startswith("generativelanguage"):
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": self.reply}]}}],
                    "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": self.reply}}],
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


@pytest.fixture
def owner(company: Company) -> SignedIn:
    return owner_with_2fa(company)


def put(owner: SignedIn, **changes: Any) -> httpx.Response:
    body = {
        "enabled": False,
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "key_source": "platform",
        "monthly_limit_usd": "25.00",
        **changes,
    }
    return owner.client.put(SETTINGS, json=body, headers=owner.headers)


def enable(owner: SignedIn, **changes: Any) -> dict[str, Any]:
    r = put(owner, enabled=True, accept_terms=True, **changes)
    assert r.status_code == 200, r.text
    result: dict[str, Any] = r.json()
    return result


def usage_rows(engine: Engine, company: Company) -> list[Any]:
    with tenant_transaction(engine, company.tenant_id) as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(
                    "SELECT purpose, provider, key_source, input_tokens, output_tokens, "
                    "cost_usd, ok "
                    "FROM ai_usage ORDER BY id"
                )
            ).all()
        ]


# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------


def test_off_by_default(owner: SignedIn) -> None:
    body = owner.client.get(SETTINGS).json()
    assert body == {
        "enabled": False,
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "key_source": "platform",
        "own_key_provider": None,
        "own_key_hint": None,
        "monthly_limit_usd": "25.00",
        "consented_at": None,
        "usage_this_month": {"calls": 0, "cost_usd": "0", "platform_cost_usd": "0"},
    }


def test_model_list(owner: SignedIn) -> None:
    providers = owner.client.get("/api/ai/models").json()
    assert [p["id"] for p in providers] == ["anthropic", "openai", "google", "xai"]
    assert providers[0]["models"][0]["id"] == "claude-sonnet-5-5"
    assert {p["platform_key"] for p in providers} == {False}


def test_turning_on_needs_the_owners_agreement(
    owner: SignedIn, company: Company, engine: Engine
) -> None:
    r = put(owner, enabled=True)
    assert r.status_code == 422
    assert "agree" in r.json()["detail"]

    body = enable(owner)
    assert body["enabled"] is True and body["consented_at"] is not None
    # Agreement is recorded once; later changes don't need it again.
    again = put(owner, enabled=True, model="claude-haiku-5-5")
    assert again.status_code == 200 and again.json()["model"] == "claude-haiku-5-5"
    assert again.json()["consented_at"] == body["consented_at"]
    with tenant_transaction(engine, company.tenant_id) as conn:
        details = conn.execute(
            text(
                "SELECT details FROM audit_log WHERE action = 'ai_settings_updated' "
                "ORDER BY seq DESC LIMIT 1"
            )
        ).scalar_one()
    assert details["model"] == "claude-haiku-5-5" and details["new_key"] is False


def test_the_model_must_match_the_provider(owner: SignedIn) -> None:
    assert put(owner, model="gpt-5.4").status_code == 422
    assert put(owner, model="made-up").status_code == 422
    assert put(owner, provider="openai", model="gpt-5.4").status_code == 200


def test_own_key_is_sealed_and_never_shown(
    owner: SignedIn, company: Company, engine: Engine
) -> None:
    assert put(owner, key_source="own").status_code == 422
    body = put(owner, key_source="own", own_key="  sk-ant-own-secret-1234 ").json()
    assert body["own_key_hint"] == "1234" and body["own_key_provider"] == "anthropic"
    with tenant_transaction(engine, company.tenant_id) as conn:
        sealed = bytes(conn.execute(text("SELECT own_key_enc FROM ai_settings")).scalar_one())
    assert b"sk-ant-own-secret" not in sealed and sealed[0] == 2
    # Keeping the stored key: no key sent.
    assert put(owner, key_source="own").status_code == 200
    # A key belongs to one provider.
    r = put(owner, key_source="own", provider="openai", model="gpt-5.4")
    assert r.status_code == 422 and "OpenAI" in r.json()["detail"]
    kept = put(owner, provider="openai", model="gpt-5.4").json()
    assert kept["own_key_provider"] == "anthropic" and kept["own_key_hint"] == "1234"


def test_settings_by_role(app: FastAPI, owner: SignedIn, company: Company) -> None:
    email = f"sales@{company.slug}.example.com"
    sales = invite_and_join(app, owner, company.slug, email, "sales")
    headers = login_ok(sales, email)
    body = sales.get(SETTINGS).json()
    assert body["usage_this_month"] is None and body["monthly_limit_usd"] is None
    valid = {
        "enabled": False,
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "key_source": "platform",
        "monthly_limit_usd": "25.00",
    }
    assert sales.put(SETTINGS, json=valid, headers=headers).status_code == 403
    assert sales.post("/api/ai/test", headers=headers).status_code == 403


# ---------------------------------------------------------------------------------------------
# Testing the connection
# ---------------------------------------------------------------------------------------------


def test_connection_test_with_parttrails_key(
    owner: SignedIn, company: Company, engine: Engine, models: FakeModels
) -> None:
    r = owner.client.post("/api/ai/test", headers=owner.headers)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["model"] == "claude-sonnet-5-5"
    assert models.requests[0].headers["x-api-key"] == "platform-key"
    assert models.body()["messages"] == [{"role": "user", "content": "Reply with OK."}]
    assert usage_rows(engine, company) == [
        ("connection_test", "anthropic", "platform", 1000, 100, Decimal("0.003000"), True)
    ]
    usage = owner.client.get(SETTINGS).json()["usage_this_month"]
    assert usage == {"calls": 1, "cost_usd": "0.003000", "platform_cost_usd": "0.003000"}


def test_connection_test_with_own_key(owner: SignedIn, models: FakeModels) -> None:
    put(owner, provider="xai", model="grok-4.3", key_source="own", own_key="xai-own-key-5678")
    assert owner.client.post("/api/ai/test", headers=owner.headers).status_code == 200
    assert models.requests[0].headers["authorization"] == "Bearer xai-own-key-5678"


def test_connection_test_without_a_key(owner: SignedIn, models: FakeModels) -> None:
    put(owner, provider="openai", model="gpt-5.4")
    r = owner.client.post("/api/ai/test", headers=owner.headers)
    assert r.status_code == 409 and "no key" in r.json()["detail"]
    assert models.requests == []


def test_connection_test_refused(
    owner: SignedIn, company: Company, engine: Engine, models: FakeModels
) -> None:
    models.status = 401
    r = owner.client.post("/api/ai/test", headers=owner.headers)
    assert r.status_code == 502 and "refused the key" in r.json()["detail"]
    assert usage_rows(engine, company)[-1][-1] is False


def test_monthly_limit(
    owner: SignedIn, models: FakeModels, company: Company, engine: Engine
) -> None:
    put(owner, monthly_limit_usd="0.00")
    r = owner.client.post("/api/ai/test", headers=owner.headers)
    assert r.status_code == 409 and "limit" in r.json()["detail"]
    # The limit is for PartTrail's keys; a company's own key isn't capped.
    put(owner, monthly_limit_usd="0.00", key_source="own", own_key="sk-ant-own-9999")
    assert owner.client.post("/api/ai/test", headers=owner.headers).status_code == 200
    # Last month's spending doesn't count.
    with tenant_transaction(engine, company.tenant_id) as conn:
        conn.execute(
            text(
                "INSERT INTO ai_usage (tenant_id, occurred_at, purpose, provider, model, "
                "key_source, input_tokens, output_tokens, cost_usd, duration_ms, ok) VALUES "
                "(:t, now() - interval '45 days', 'old', 'anthropic', 'm', 'platform', "
                "1, 1, 99, 1, true)"
            ),
            {"t": company.tenant_id},
        )
        assert ai.month_usage(conn).calls == 1


# ---------------------------------------------------------------------------------------------
# The gateway
# ---------------------------------------------------------------------------------------------


def test_nothing_is_sent_while_ai_is_off(
    app: FastAPI, owner: SignedIn, company: Company, models: FakeModels
) -> None:
    with pytest.raises(ai.AiDisabled):
        app.state.ai.complete(
            company.tenant_id, None, purpose="ask", system="s", messages=[Message("user", "hi")]
        )
    assert models.requests == []


def test_names_are_masked_on_the_way_out_and_back(
    app: FastAPI,
    owner: SignedIn,
    company: Company,
    models: FakeModels,
    spans: InMemorySpanExporter,
) -> None:
    enable(owner)
    models.reply = "[CUSTOMER_1] owes the most; email [EMAIL_1]."
    masker = Masker([("customer", "Ridgeway Haulage")])
    answer = app.state.ai.complete(
        company.tenant_id,
        None,
        purpose="ask",
        system="You answer questions about Ridgeway Haulage and others.",
        messages=[
            Message("user", "Who owes most? Ridgeway Haulage, ap@ridgewayhaul.ca, owes $6,120.")
        ],
        masker=masker,
    )
    sent = json.dumps(models.body())
    assert "Ridgeway" not in sent and "ridgewayhaul" not in sent and "$6,120" in sent
    assert answer.text == "Ridgeway Haulage owes the most; email ap@ridgewayhaul.ca."
    assert answer.cost_usd == Decimal("0.003000") and answer.input_tokens == 1000
    (span,) = spans.get_finished_spans()
    attributes = json.dumps(dict(span.attributes or {}))
    assert "Ridgeway" not in attributes and "ridgewayhaul" not in attributes
    assert "[CUSTOMER_1]" in attributes


def test_failures_are_traced_and_raised(
    app: FastAPI, owner: SignedIn, company: Company, models: FakeModels, spans: InMemorySpanExporter
) -> None:
    enable(owner)
    models.status = 503
    with pytest.raises(ProviderError):
        app.state.ai.complete(
            company.tenant_id, None, purpose="ask", system="s", messages=[Message("user", "hi")]
        )
    (span,) = spans.get_finished_spans()
    assert dict(span.attributes or {})["error.type"] == "unavailable"


def test_a_key_for_another_provider_is_not_used(
    app: FastAPI, owner: SignedIn, company: Company, models: FakeModels, engine: Engine
) -> None:
    put(owner, key_source="own", own_key="sk-ant-own-1111")
    with tenant_transaction(engine, company.tenant_id) as conn:
        conn.execute(text("UPDATE ai_settings SET provider = 'openai', model = 'gpt-5.4'"))
    with pytest.raises(ai.AiNotConfigured):
        app.state.ai.complete(
            company.tenant_id,
            None,
            purpose="ask",
            system="s",
            messages=[Message("user", "hi")],
            require_enabled=False,
        )
    assert models.requests == []


def test_own_key_survives_key_rotation(
    owner: SignedIn, company: Company, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(owner, key_source="own", own_key="sk-ant-own-rotate")
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    assert cli_main(["rotate-key", "--slug", company.slug]) == 0
    assert owner.client.post("/api/ai/test", headers=owner.headers).status_code == 200
    assert models.requests[-1].headers["x-api-key"] == "sk-ant-own-rotate"
