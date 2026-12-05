"""Database engine and tenant-scoped transactions.

All tenant data access goes through tenant_transaction(). It switches to a role that row-level
security applies to and sets the tenant for this transaction only, so a pooled connection never
carries one tenant's setting into another request.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import Connection, Engine, create_engine, text

from app.core.config import Settings

APP_ROLE = "parttrail_app"
AI_READER_ROLE = "parttrail_ai_reader"
ALLOWED_ROLES = frozenset({APP_ROLE, AI_READER_ROLE})


def make_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
    )


def check_role(role: str) -> str:
    """Only known roles may be used: the name is put into SQL as an identifier."""
    if role not in ALLOWED_ROLES:
        raise ValueError(f"unknown database role: {role!r}")
    return role


@contextmanager
def tenant_transaction(
    engine: Engine, tenant_id: UUID, role: str = APP_ROLE
) -> Iterator[Connection]:
    """Open a transaction that can only see and change one tenant's rows."""
    if not isinstance(tenant_id, UUID):
        raise TypeError("tenant_id must be a UUID")
    role = check_role(role)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        conn.execute(
            text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(tenant_id)}
        )
        yield conn


@contextmanager
def no_tenant_transaction(engine: Engine) -> Iterator[Connection]:
    """A transaction as the app role with no tenant set: for pre-login lookups only."""
    with engine.begin() as conn:
        conn.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
        yield conn
