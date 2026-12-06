"""The one way PartTrail calls an AI model.

Every call goes through `Gateway.complete`, which:
1. checks the company turned AI on (it is off until the owner agrees),
2. picks the key: PartTrail's (with a monthly spending cap) or the company's own,
3. masks names, emails, phone numbers, card and SIN numbers before anything leaves,
4. traces the call to Phoenix (masked text only) and records tokens, cost and time,
5. puts the masked names back into the answer.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

import httpx
from opentelemetry.trace import Tracer
from sqlalchemy import Connection, Engine, text

from app.ai import catalogue, providers
from app.ai.catalogue import Provider
from app.ai.privacy import Masker
from app.ai.tracing import llm_span
from app.core.config import Settings
from app.core.keyring import TenantCipher
from app.core.logs import Redactor, get_logger
from app.db.keystore import DbKeyStore
from app.db.session import tenant_transaction
from app.security import ai_key_context

log = get_logger("parttrail.ai")

KeySource = Literal["platform", "own"]


class AiDisabled(Exception):
    """The company hasn't turned AI on."""


class AiNotConfigured(Exception):
    """No key is available for the chosen provider."""


class AiBudgetReached(Exception):
    """This month's spending through PartTrail's keys has reached the company's cap."""


@dataclass(frozen=True)
class AiConfig:
    enabled: bool
    provider: Provider
    model: str
    key_source: KeySource
    own_key_provider: Provider | None
    own_key_hint: str | None
    monthly_limit_usd: Decimal
    consented_at: datetime | None


DEFAULT = AiConfig(
    enabled=False,
    provider="anthropic",
    model=catalogue.DEFAULT_MODEL["anthropic"],
    key_source="platform",
    own_key_provider=None,
    own_key_hint=None,
    monthly_limit_usd=Decimal("25.00"),
    consented_at=None,
)


def load(conn: Connection) -> AiConfig:
    row = conn.execute(
        text(
            "SELECT enabled, provider, model, key_source, own_key_provider, own_key_hint, "
            "monthly_limit_usd, consented_at FROM ai_settings"
        )
    ).one_or_none()
    return AiConfig(*row) if row else DEFAULT


@dataclass(frozen=True)
class Usage:
    calls: int
    cost_usd: Decimal  # everything this month
    platform_cost_usd: Decimal  # the part that counts toward the cap


def month_usage(conn: Connection) -> Usage:
    """This calendar month, in the company's time zone."""
    row = conn.execute(
        text(
            "SELECT count(*), coalesce(sum(u.cost_usd), 0), "
            "coalesce(sum(u.cost_usd) FILTER (WHERE u.key_source = 'platform'), 0) "
            "FROM ai_usage u JOIN tenants t ON t.id = u.tenant_id "
            "WHERE (u.occurred_at AT TIME ZONE t.timezone) "
            ">= date_trunc('month', now() AT TIME ZONE t.timezone)"
        )
    ).one()
    return Usage(int(row[0]), Decimal(row[1]), Decimal(row[2]))


def save(
    conn: Connection,
    cipher: TenantCipher,
    tenant_id: UUID,
    user_id: UUID,
    *,
    enabled: bool,
    provider: Provider,
    model: str,
    key_source: KeySource,
    own_key: str | None,
    monthly_limit_usd: Decimal,
    consent: bool,
) -> AiConfig:
    """Store the company's choices. `own_key` None keeps the stored key; it is sealed like the
    QuickBooks tokens and only its last 4 characters are ever shown again."""
    current = load(conn)
    sealed: bytes | None = None
    hint = current.own_key_hint
    key_provider = current.own_key_provider
    if own_key:
        sealed = cipher.seal(
            DbKeyStore(conn), tenant_id, own_key.encode(), ai_key_context(tenant_id, "")
        )
        hint, key_provider = own_key[-4:], provider
    consented = current.consented_at is not None or consent
    values = {
        "t": tenant_id,
        "enabled": enabled and consented,
        "provider": provider,
        "model": model,
        "source": key_source,
        "key": sealed,
        "key_provider": key_provider,
        "hint": hint,
        "limit": monthly_limit_usd,
        "consent": consent and current.consented_at is None,
        "user": str(user_id),
    }
    # An update first: Postgres checks a row's rules on the new row before ON CONFLICT would
    # merge it with the stored key and consent, so an upsert can't keep them.
    updated = conn.execute(
        text(
            """
            UPDATE ai_settings SET
                enabled = :enabled, provider = :provider, model = :model, key_source = :source,
                own_key_enc = coalesce(CAST(:key AS bytea), own_key_enc),
                own_key_provider = :key_provider, own_key_hint = :hint,
                monthly_limit_usd = :limit,
                consented_by = coalesce(consented_by,
                                        CASE WHEN :consent THEN CAST(:user AS uuid) END),
                consented_at = coalesce(consented_at, CASE WHEN :consent THEN now() END),
                updated_at = now()
            WHERE tenant_id = :t
            """
        ),
        values,
    )
    if updated.rowcount == 0:
        conn.execute(
            text(
                """
                INSERT INTO ai_settings (tenant_id, enabled, provider, model, key_source,
                    own_key_enc, own_key_provider, own_key_hint, monthly_limit_usd,
                    consented_by, consented_at)
                VALUES (:t, :enabled, :provider, :model, :source, :key, :key_provider, :hint,
                    :limit, CASE WHEN :consent THEN CAST(:user AS uuid) END,
                    CASE WHEN :consent THEN now() END)
                """
            ),
            values,
        )
    return load(conn)


def platform_key(settings: Settings, provider: Provider) -> str:
    keys = {
        "anthropic": settings.ai_anthropic_api_key,
        "openai": settings.ai_openai_api_key,
        "google": settings.ai_google_api_key,
        "xai": settings.ai_xai_api_key,
    }
    return keys[provider].get_secret_value()


@dataclass(frozen=True)
class Answer:
    text: str  # with masked names put back
    provider: Provider
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    duration_ms: int


class Gateway:
    def __init__(
        self,
        cipher: TenantCipher,
        settings: Settings,
        http: httpx.Client,
        redactor: Redactor,
        tracer: Tracer | None = None,
    ) -> None:
        self.cipher = cipher
        self.settings = settings
        self.http = http
        self.redactor = redactor
        self.tracer = tracer

    def _key(self, conn: Connection, tenant_id: UUID, config: AiConfig) -> str:
        if config.key_source == "own":
            if config.own_key_provider != config.provider:
                raise AiNotConfigured
            sealed = conn.execute(text("SELECT own_key_enc FROM ai_settings")).scalar_one()
            return self.cipher.open(
                DbKeyStore(conn), tenant_id, bytes(sealed), ai_key_context(tenant_id, "")
            ).decode()
        key = platform_key(self.settings, config.provider)
        if not key:
            raise AiNotConfigured
        if month_usage(conn).platform_cost_usd >= config.monthly_limit_usd:
            raise AiBudgetReached
        return key

    def complete(
        self,
        engine: Engine,
        tenant_id: UUID,
        user_id: UUID | None,
        *,
        purpose: str,
        system: str,
        messages: list[providers.Message],
        masker: Masker | None = None,
        max_tokens: int = 1024,
        json: bool = False,
        require_enabled: bool = True,
        unmask: bool = True,
    ) -> Answer:
        masker = masker or Masker()
        with tenant_transaction(engine, tenant_id) as conn:
            config = load(conn)
            if require_enabled and not config.enabled:
                raise AiDisabled
            key = self._key(conn, tenant_id, config)
        request = providers.Request(
            model=config.model,
            system=masker.mask(system),
            messages=tuple(providers.Message(m.role, masker.mask(m.content)) for m in messages),
            max_tokens=max_tokens,
            json=json,
        )
        started = time.monotonic()
        with llm_span(
            self.tracer,
            self.redactor,
            provider=config.provider,
            model=config.model,
            purpose=purpose,
            tenant_id=str(tenant_id),
        ) as span:
            span.request(request.system, [(m.role, m.content) for m in request.messages])
            try:
                completion = providers.call(self.http, config.provider, request, key)
            except providers.ProviderError as exc:
                span.failed(exc.kind, exc.message)
                self._record(engine, tenant_id, user_id, purpose, config, 0, 0, started, ok=False)
                log.warning(
                    "ai.call.failed",
                    extra={"provider": config.provider, "kind": exc.kind, "status": exc.status},
                )
                raise
            cost = catalogue.cost(config.model, completion.input_tokens, completion.output_tokens)
            span.answer(completion.text, completion.input_tokens, completion.output_tokens, cost)
        duration = self._record(
            engine,
            tenant_id,
            user_id,
            purpose,
            config,
            completion.input_tokens,
            completion.output_tokens,
            started,
            ok=True,
        )
        log.info(
            "ai.call",
            extra={
                "provider": config.provider,
                "model": config.model,
                "purpose": purpose,
                "input_tokens": completion.input_tokens,
                "output_tokens": completion.output_tokens,
                "cost_usd": str(cost),
                "duration_ms": duration,
            },
        )
        return Answer(
            text=masker.unmask(completion.text) if unmask else completion.text,
            provider=config.provider,
            model=config.model,
            input_tokens=completion.input_tokens,
            output_tokens=completion.output_tokens,
            cost_usd=cost,
            duration_ms=duration,
        )

    def _record(
        self,
        engine: Engine,
        tenant_id: UUID,
        user_id: UUID | None,
        purpose: str,
        config: AiConfig,
        input_tokens: int,
        output_tokens: int,
        started: float,
        *,
        ok: bool,
    ) -> int:
        duration = int((time.monotonic() - started) * 1000)
        with tenant_transaction(engine, tenant_id) as conn:
            conn.execute(
                text(
                    "INSERT INTO ai_usage (tenant_id, user_id, purpose, provider, model, "
                    "key_source, input_tokens, output_tokens, cost_usd, duration_ms, ok) "
                    "VALUES (:t, :u, :purpose, :provider, :model, :source, :i, :o, :cost, :ms, :ok)"
                ),
                {
                    "t": tenant_id,
                    "u": user_id,
                    "purpose": purpose,
                    "provider": config.provider,
                    "model": config.model,
                    "source": config.key_source,
                    "i": input_tokens,
                    "o": output_tokens,
                    "cost": catalogue.cost(config.model, input_tokens, output_tokens),
                    "ms": duration,
                    "ok": ok,
                },
            )
        return duration
