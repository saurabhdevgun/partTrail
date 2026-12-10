"""AI settings: off until the owner turns it on and agrees how data is used.

Who sees what: everyone signed in sees whether AI is on and which model; spending is shown to
those with view_money; only the owner (manage_company) changes anything or tests the key.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.ai import catalogue, datasets, sqlguard
from app.ai import gateway as ai
from app.ai.assistant import Assistant, Route, Turn
from app.ai.catalogue import Provider
from app.ai.providers import Message, ProviderError
from app.api.deps import Auth, EngineDep, FullSessionDep, SettingsDep, client_ip, require
from app.auth import service
from app.auth.permissions import Permission, can
from app.core.keyring import TenantCipher
from app.db.session import tenant_transaction
from app.quickbooks import importer

router = APIRouter(prefix="/api/ai", tags=["ai"])

OwnerDep = Annotated[Auth, Depends(require(Permission.MANAGE_COMPANY))]
AssistantDep = Annotated[Auth, Depends(require(Permission.USE_ASSISTANT))]


def get_gateway(request: Request) -> ai.Gateway:
    gateway: ai.Gateway = request.app.state.ai
    return gateway


def get_cipher(request: Request) -> TenantCipher:
    cipher: TenantCipher = request.app.state.cipher
    return cipher


GatewayDep = Annotated[ai.Gateway, Depends(get_gateway)]
CipherDep = Annotated[TenantCipher, Depends(get_cipher)]


class ModelOut(BaseModel):
    id: str
    label: str
    input_per_million: Decimal
    output_per_million: Decimal


class ProviderOut(BaseModel):
    id: Provider
    name: str
    platform_key: bool  # PartTrail can pay for this one
    models: list[ModelOut]


@router.get("/models", response_model=list[ProviderOut])
def models(auth: FullSessionDep, settings: SettingsDep) -> list[ProviderOut]:
    return [
        ProviderOut(
            id=provider,
            name=catalogue.PROVIDER_NAMES[provider],
            platform_key=bool(ai.platform_key(settings, provider)),
            models=[
                ModelOut(
                    id=m.id,
                    label=m.label,
                    input_per_million=m.input_per_million,
                    output_per_million=m.output_per_million,
                )
                for m in catalogue.MODELS
                if m.provider == provider
            ],
        )
        for provider in catalogue.PROVIDERS
    ]


class UsageOut(BaseModel):
    calls: int
    cost_usd: Decimal
    platform_cost_usd: Decimal


class AiSettingsOut(BaseModel):
    enabled: bool
    provider: Provider
    model: str
    key_source: Literal["platform", "own"]
    own_key_provider: Provider | None
    own_key_hint: str | None  # last 4 characters
    monthly_limit_usd: Decimal | None  # view_money
    consented_at: datetime | None
    usage_this_month: UsageOut | None  # view_money


def _out(auth: Auth, config: ai.AiConfig, usage: ai.Usage) -> AiSettingsOut:
    money = can(auth.session.role, Permission.VIEW_MONEY)
    return AiSettingsOut(
        enabled=config.enabled,
        provider=config.provider,
        model=config.model,
        key_source=config.key_source,
        own_key_provider=config.own_key_provider,
        own_key_hint=config.own_key_hint,
        monthly_limit_usd=config.monthly_limit_usd if money else None,
        consented_at=config.consented_at,
        usage_this_month=UsageOut(**vars(usage)) if money else None,
    )


@router.get("/settings", response_model=AiSettingsOut)
def get_settings(auth: FullSessionDep, engine: EngineDep) -> AiSettingsOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        return _out(auth, ai.load(conn), ai.month_usage(conn))


class AiSettingsIn(BaseModel):
    enabled: bool
    provider: Provider
    model: str = Field(min_length=1, max_length=100)
    key_source: Literal["platform", "own"]
    own_key: str | None = Field(default=None, min_length=8, max_length=400)
    monthly_limit_usd: Decimal = Field(ge=0, le=10_000, decimal_places=2)
    accept_terms: bool = False


@router.put("/settings", response_model=AiSettingsOut)
def put_settings(
    body: AiSettingsIn,
    request: Request,
    auth: OwnerDep,
    engine: EngineDep,
    cipher: CipherDep,
) -> AiSettingsOut:
    model = catalogue.BY_ID.get(body.model)
    if model is None or model.provider != body.provider:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Pick a model from the list.")
    own_key = body.own_key.strip() if body.own_key else None
    with tenant_transaction(engine, auth.tenant.id) as conn:
        current = ai.load(conn)
        if body.enabled and current.consented_at is None and not body.accept_terms:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Please confirm you agree to how the AI assistant uses your data.",
            )
        if body.key_source == "own" and not own_key and current.own_key_provider != body.provider:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"Add your {catalogue.PROVIDER_NAMES[body.provider]} key, or use PartTrail's.",
            )
        saved = ai.save(
            conn,
            cipher,
            auth.tenant.id,
            auth.session.user_id,
            enabled=body.enabled,
            provider=body.provider,
            model=body.model,
            key_source=body.key_source,
            own_key=own_key,
            monthly_limit_usd=body.monthly_limit_usd,
            consent=body.accept_terms,
        )
        service.audit(
            conn,
            auth.tenant.id,
            "ai_settings_updated",
            actor=auth.session.user_id,
            ip=client_ip(request),
            details={
                "enabled": saved.enabled,
                "provider": saved.provider,
                "model": saved.model,
                "key_source": saved.key_source,
                "new_key": own_key is not None,
                "monthly_limit_usd": str(saved.monthly_limit_usd),
            },
        )
        return _out(auth, saved, ai.month_usage(conn))


class TestOut(BaseModel):
    ok: bool
    model: str
    duration_ms: int


@contextmanager
def explained_failures() -> Iterator[None]:
    """Turn the gateway's refusals into messages people can act on."""
    try:
        yield
    except ai.AiDisabled as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The AI assistant is off. The owner can turn it on in Settings.",
        ) from exc
    except ai.AiNotConfigured as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "There's no key for this provider yet. Add yours, or pick one PartTrail provides.",
        ) from exc
    except ai.AiBudgetReached as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This month's AI spending limit has been reached."
        ) from exc
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, exc.message) from exc


@router.post("/test", response_model=TestOut)
def test_connection(auth: OwnerDep, engine: EngineDep, gateway: GatewayDep) -> TestOut:
    """Check the chosen model and key answer. Sends no company data."""
    with explained_failures():
        answer = gateway.complete(
            engine,
            auth.tenant.id,
            auth.session.user_id,
            purpose="connection_test",
            system="You are checking a connection. Reply with the single word OK.",
            messages=[Message("user", "Reply with OK.")],
            max_tokens=16,
            require_enabled=False,
        )
    return TestOut(ok=True, model=answer.model, duration_ms=answer.duration_ms)


class TurnIn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    history: list[TurnIn] = Field(default_factory=list, max_length=20)


class TableOut(BaseModel):
    columns: list[str]
    rows: list[list[str | None]]
    truncated: bool


class AskOut(BaseModel):
    route: Route
    answer: str
    sql: str | None
    table: TableOut | None
    # Where a data answer came from, and how current that copy of QuickBooks is.
    sources: list[str] = []
    synced_up_to: datetime | None = None


@router.post("/ask", response_model=AskOut)
def ask(
    body: AskIn,
    request: Request,
    auth: AssistantDep,
    engine: EngineDep,
    gateway: GatewayDep,
) -> AskOut:
    """Answer a question about the company's data, within what the person's role may see."""
    question = body.question.strip()
    if not question:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Type a question first.")
    with explained_failures():
        reply = Assistant(engine, gateway, request.app.state.question_filter).ask(
            auth.tenant.id,
            auth.session.user_id,
            auth.session.role,
            question,
            [Turn(t.role, t.content) for t in body.history],
        )
    table = reply.table
    sources: list[str] = []
    synced: datetime | None = None
    if reply.sql and table is not None:  # an answer that ran: say what it read
        used = sqlguard.views_used(reply.sql, [v.name for v in datasets.VIEWS])
        sources = [datasets.TITLES.get(name, name) for name in used]
        with tenant_transaction(engine, auth.tenant.id) as conn:
            synced = conn.execute(
                text("SELECT last_change_sync_at FROM sync_state WHERE entity = :e"),
                {"e": importer.CHANGES},
            ).scalar_one_or_none()
    return AskOut(
        route=reply.route,
        answer=reply.answer,
        sql=reply.sql,
        sources=sources,
        synced_up_to=synced,
        table=TableOut(columns=table.columns, rows=table.rows, truncated=table.truncated)
        if table
        else None,
    )
