"""The company's QuickBooks connection: one-time states, sealed tokens, refresh, disconnect.

Every function runs inside a tenant_transaction(). Tokens are sealed with the company's key
(see app/core/keyring.py) and never leave this module in plain text except to call Intuit.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import Connection, text

from app.core import tokens
from app.core.keyring import TenantCipher
from app.db.keystore import DbKeyStore
from app.quickbooks.oauth import IntuitAuthError, IntuitOAuth, IntuitUnavailable, TokenSet
from app.security import qbo_access_context, qbo_refresh_context

STATE_LIFETIME = timedelta(minutes=10)
REFRESH_MARGIN = timedelta(minutes=5)

Status = Literal["connected", "needs_reauth", "disconnected"]


class NotConnected(Exception):
    """This company has not connected QuickBooks (or disconnected it)."""


class NeedsReconnect(Exception):
    """Intuit no longer accepts our tokens; the owner must connect QuickBooks again."""


class ConnectError(Exception):
    """Connecting was refused. `code` goes into the redirect so the page can explain it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def access_context(tenant_id: UUID) -> str:
    return qbo_access_context(tenant_id, "")


def refresh_context(tenant_id: UUID) -> str:
    return qbo_refresh_context(tenant_id, "")


def now_utc() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------------------------
# One-time state values
# ---------------------------------------------------------------------------------------------


def new_state(conn: Connection, tenant_id: UUID, slug: str, user_id: UUID) -> str:
    """A state value "<company subdomain>.<random>" that works once, for this user, 10 minutes."""
    secret = tokens.new_token()
    conn.execute(
        text(
            "INSERT INTO oauth_states (state_hash, tenant_id, user_id, provider, expires_at) "
            "VALUES (:h, :t, :u, 'quickbooks', :exp)"
        ),
        {
            "h": tokens.token_hash(secret),
            "t": tenant_id,
            "u": user_id,
            "exp": now_utc() + STATE_LIFETIME,
        },
    )
    return f"{slug}.{secret}"


def split_state(state: str) -> tuple[str, str] | None:
    slug, dot, secret = state.partition(".")
    if not dot or not slug or len(secret) < 20:
        return None
    return slug, secret


def use_state(conn: Connection, secret: str, user_id: UUID) -> None:
    """Consume a state value. Raises ConnectError if it is unknown, used, expired or not theirs."""
    row = conn.execute(
        text(
            "SELECT user_id, expires_at, used_at FROM oauth_states "
            "WHERE state_hash = :h AND provider = 'quickbooks' FOR UPDATE"
        ),
        {"h": tokens.token_hash(secret)},
    ).one_or_none()
    if row is None or row.used_at is not None:
        raise ConnectError("expired")
    conn.execute(
        text("UPDATE oauth_states SET used_at = :now WHERE state_hash = :h"),
        {"now": now_utc(), "h": tokens.token_hash(secret)},
    )
    if row.expires_at <= now_utc():
        raise ConnectError("expired")
    if row.user_id != user_id:
        raise ConnectError("wrong_user")


# ---------------------------------------------------------------------------------------------
# Saving and reading the connection
# ---------------------------------------------------------------------------------------------


def check_realm(conn: Connection, tenant_id: UUID, realm_id: str) -> None:
    """One QuickBooks company belongs to one PartTrail account, and vice versa."""
    owner = conn.execute(
        text("SELECT tenant_id_for_realm(:r)"), {"r": realm_id}
    ).scalar_one_or_none()
    if owner is not None and owner != tenant_id:
        raise ConnectError("other_account")
    current = conn.execute(text("SELECT realm_id FROM qbo_connections")).scalar_one_or_none()
    if current is not None and current != realm_id:
        # Mixing two companies' books in one account would corrupt every report.
        raise ConnectError("different_company")


def save_tokens(
    conn: Connection,
    cipher: TenantCipher,
    tenant_id: UUID,
    realm_id: str,
    environment: str,
    token_set: TokenSet,
    *,
    user_id: UUID | None = None,
) -> None:
    store = DbKeyStore(conn)
    conn.execute(
        text(
            """
            INSERT INTO qbo_connections (tenant_id, realm_id, environment, access_token_enc,
                refresh_token_enc, access_token_expires_at, refresh_token_expires_at, status,
                connected_by, connected_at, last_refreshed_at)
            VALUES (:t, :r, :env, :a, :rf, :aexp, :rexp, 'connected', :u, :now, :now)
            ON CONFLICT (tenant_id) DO UPDATE SET
                realm_id = EXCLUDED.realm_id,
                environment = EXCLUDED.environment,
                access_token_enc = EXCLUDED.access_token_enc,
                refresh_token_enc = EXCLUDED.refresh_token_enc,
                access_token_expires_at = EXCLUDED.access_token_expires_at,
                refresh_token_expires_at = EXCLUDED.refresh_token_expires_at,
                status = 'connected',
                connected_by = coalesce(EXCLUDED.connected_by, qbo_connections.connected_by),
                connected_at = CASE
                    WHEN EXCLUDED.connected_by IS NULL THEN qbo_connections.connected_at
                    ELSE EXCLUDED.connected_at
                END,
                last_refreshed_at = EXCLUDED.last_refreshed_at
            """
        ),
        {
            "t": tenant_id,
            "r": realm_id,
            "env": environment,
            "a": cipher.seal(
                store, tenant_id, token_set.access_token.encode(), access_context(tenant_id)
            ),
            "rf": cipher.seal(
                store, tenant_id, token_set.refresh_token.encode(), refresh_context(tenant_id)
            ),
            "aexp": token_set.access_expires_at,
            "rexp": token_set.refresh_expires_at,
            "u": user_id,
            "now": now_utc(),
        },
    )


def set_company_name(conn: Connection, name: str) -> None:
    conn.execute(text("UPDATE qbo_connections SET company_name = :n"), {"n": name[:200]})


@dataclass(frozen=True)
class ConnectionInfo:
    status: Status
    realm_id: str | None = None
    environment: str | None = None
    company_name: str | None = None
    connected_at: datetime | None = None


def info(conn: Connection) -> ConnectionInfo:
    row = conn.execute(
        text(
            "SELECT status, realm_id, environment, company_name, connected_at FROM qbo_connections"
        )
    ).one_or_none()
    if row is None:
        return ConnectionInfo(status="disconnected")
    if row.status == "disconnected":
        return ConnectionInfo(status="disconnected")
    return ConnectionInfo(
        row.status, row.realm_id, row.environment, row.company_name, row.connected_at
    )


@dataclass(frozen=True)
class Access:
    realm_id: str
    environment: str
    access_token: str


def access_token(
    conn: Connection,
    cipher: TenantCipher,
    oauth: IntuitOAuth,
    tenant_id: UUID,
    *,
    force_refresh: bool = False,
) -> Access | None:
    """A working access token, refreshing it when it is about to expire.

    Returns None when Intuit has revoked our access: the connection is marked needs_reauth and
    the caller must let the transaction commit so that is saved. Raises NotConnected if there is
    no connection, NeedsReconnect if it was already marked, IntuitUnavailable if Intuit is down.
    """
    row = conn.execute(
        text(
            "SELECT realm_id, environment, status, access_token_enc, refresh_token_enc, "
            "access_token_expires_at FROM qbo_connections FOR UPDATE"
        )
    ).one_or_none()
    if row is None or row.status == "disconnected" or row.refresh_token_enc is None:
        raise NotConnected
    if row.status == "needs_reauth":
        raise NeedsReconnect
    store = DbKeyStore(conn)
    fresh_enough = row.access_token_expires_at - REFRESH_MARGIN > now_utc()
    if fresh_enough and not force_refresh:
        token = cipher.open(
            store, tenant_id, bytes(row.access_token_enc), access_context(tenant_id)
        )
        return Access(row.realm_id, row.environment, token.decode())

    refresh = cipher.open(
        store, tenant_id, bytes(row.refresh_token_enc), refresh_context(tenant_id)
    )
    try:
        new = oauth.refresh(refresh.decode())
    except IntuitAuthError:
        conn.execute(text("UPDATE qbo_connections SET status = 'needs_reauth'"))
        return None
    save_tokens(conn, cipher, tenant_id, row.realm_id, row.environment, new)
    return Access(row.realm_id, row.environment, new.access_token)


def disconnect(conn: Connection, cipher: TenantCipher, oauth: IntuitOAuth, tenant_id: UUID) -> bool:
    """Revoke our access at Intuit (best effort) and forget the tokens. True if there was one."""
    row = conn.execute(
        text("SELECT refresh_token_enc FROM qbo_connections FOR UPDATE")
    ).one_or_none()
    if row is None:
        return False
    if row.refresh_token_enc is not None:
        refresh = cipher.open(
            DbKeyStore(conn), tenant_id, bytes(row.refresh_token_enc), refresh_context(tenant_id)
        )
        # The tokens are wiped below either way; Intuit also expires unused tokens on its own.
        with contextlib.suppress(IntuitAuthError, IntuitUnavailable):
            oauth.revoke(refresh.decode())
    conn.execute(
        text(
            "UPDATE qbo_connections SET status = 'disconnected', access_token_enc = NULL, "
            "refresh_token_enc = NULL, access_token_expires_at = NULL, "
            "refresh_token_expires_at = NULL"
        )
    )
    return True
