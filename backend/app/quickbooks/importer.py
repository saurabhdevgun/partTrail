"""One-time import of customers, vendors and parts from QuickBooks into our database.

- Reads every record, inactive ones included, page by page (1,000 per QuickBooks call).
- Writes in batches, each in its own tenant transaction, so a large company never holds one
  long transaction open and a failure keeps what was already saved.
- Upserts on the QuickBooks id, so running it again updates rows instead of duplicating them.
- Only one import per company runs at a time (a Postgres advisory lock, which works across
  every app server).
- Records the outcome per entity in sync_state, which the settings page shows.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import Connection, Engine, text

from app.core.keyring import TenantCipher
from app.core.logs import get_logger
from app.db.session import tenant_transaction
from app.quickbooks import connection as qbo
from app.quickbooks import mapping
from app.quickbooks.client import QboApiError, QboClient
from app.quickbooks.oauth import IntuitOAuth

log = get_logger("parttrail.quickbooks.import")

BATCH_SIZE = 500
ERROR_MAX = 300


class ImportBusy(Exception):
    """Another import for this company is still running."""


@dataclass(frozen=True)
class Entity:
    key: str  # our table and the sync_state entity name
    qbo_name: str
    to_row: Callable[[dict[str, Any]], mapping.Row | None]
    columns: tuple[str, ...]


MASTER_DATA = (
    Entity("customers", "Customer", mapping.customer, mapping.CUSTOMER_COLUMNS),
    Entity("vendors", "Vendor", mapping.vendor, mapping.VENDOR_COLUMNS),
    Entity("items", "Item", mapping.item, mapping.ITEM_COLUMNS),
)


@dataclass(frozen=True)
class EntityResult:
    entity: str
    fetched: int
    inserted: int
    updated: int
    skipped: int


def upsert_sql(entity: Entity) -> str:
    columns = ", ".join(entity.columns)
    values = ", ".join(f":{c}" for c in entity.columns)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in entity.columns if c != "qbo_id")
    # Table and column names come from the fixed MASTER_DATA list above, never from input.
    return (
        f"INSERT INTO {entity.key} (tenant_id, {columns}) VALUES (:tenant_id, {values}) "  # noqa: S608
        f"ON CONFLICT (tenant_id, qbo_id) DO UPDATE SET {updates}, updated_at = now() "
        "RETURNING (xmax = 0) AS inserted"
    )


def lock_key(tenant_id: UUID) -> int:
    digest = hashlib.sha256(b"parttrail:qbo-import:" + tenant_id.bytes).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextmanager
def import_lock(engine: Engine, tenant_id: UUID) -> Iterator[None]:
    # Autocommit: the lock lives on the connection, so no transaction stays open meanwhile.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        key = lock_key(tenant_id)
        if not conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar():
            raise ImportBusy
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})


def open_client(
    engine: Engine,
    cipher: TenantCipher,
    oauth: IntuitOAuth,
    http: httpx.Client,
    tenant_id: UUID,
) -> QboClient:
    """A QuickBooks client whose tokens are read, and refreshed, from the database as needed.

    Raises NotConnected / NeedsReconnect / IntuitUnavailable like connection.access_token().
    """

    def fetch(force: bool) -> qbo.Access:
        with tenant_transaction(engine, tenant_id) as conn:
            access = qbo.access_token(conn, cipher, oauth, tenant_id, force_refresh=force)
        # None means Intuit revoked us; the transaction above has saved needs_reauth.
        if access is None:
            raise qbo.NeedsReconnect
        return access

    first = fetch(False)
    return QboClient(
        http, first.environment, first.realm_id, lambda force: fetch(force).access_token
    )


def import_master_data(
    engine: Engine,
    tenant_id: UUID,
    client: QboClient,
    *,
    entities: tuple[Entity, ...] = MASTER_DATA,
    batch_size: int = BATCH_SIZE,
) -> list[EntityResult]:
    results = []
    with import_lock(engine, tenant_id):
        for entity in entities:
            try:
                result = _import_entity(engine, tenant_id, client, entity, batch_size)
            except Exception as exc:
                _record(engine, tenant_id, entity.key, error=_describe(exc))
                log.warning(
                    "quickbooks.import.failed",
                    extra={"entity": entity.key, "error": type(exc).__name__},
                )
                raise
            _record(engine, tenant_id, entity.key, count=result.fetched - result.skipped)
            log.info(
                "quickbooks.import.done",
                extra={
                    "entity": entity.key,
                    "fetched": result.fetched,
                    "inserted": result.inserted,
                    "updated": result.updated,
                    "skipped": result.skipped,
                },
            )
            results.append(result)
    return results


def _import_entity(
    engine: Engine, tenant_id: UUID, client: QboClient, entity: Entity, batch_size: int
) -> EntityResult:
    sql = text(upsert_sql(entity))
    fetched = inserted = updated = skipped = 0
    batch: list[mapping.Row] = []

    def flush() -> None:
        nonlocal inserted, updated
        with tenant_transaction(engine, tenant_id) as conn:
            for row in batch:
                if conn.execute(sql, {"tenant_id": tenant_id, **row}).scalar_one():
                    inserted += 1
                else:
                    updated += 1
        batch.clear()

    for record in client.query_all(entity.qbo_name, include_inactive=True):
        fetched += 1
        row = entity.to_row(record) if isinstance(record, dict) else None
        if row is None:
            skipped += 1
            continue
        batch.append(row)
        if len(batch) >= batch_size:
            flush()
    if batch:
        flush()
    return EntityResult(entity.key, fetched, inserted, updated, skipped)


def _describe(exc: Exception) -> str:
    if isinstance(exc, QboApiError):
        return f"QuickBooks error {exc.status}: {exc.message}"[:ERROR_MAX]
    if isinstance(exc, qbo.NeedsReconnect):
        return "QuickBooks needs to be connected again."
    return f"Import stopped ({type(exc).__name__})."


def _record(
    engine: Engine,
    tenant_id: UUID,
    entity: str,
    *,
    count: int | None = None,
    error: str | None = None,
) -> None:
    with tenant_transaction(engine, tenant_id) as conn:
        _save_state(conn, tenant_id, entity, count, error)


def _save_state(
    conn: Connection, tenant_id: UUID, entity: str, count: int | None, error: str | None
) -> None:
    if error is None:
        conn.execute(
            text(
                "INSERT INTO sync_state (tenant_id, entity, last_full_import_at, last_attempt_at, "
                "record_count, last_error) VALUES (:t, :e, now(), now(), :n, NULL) "
                "ON CONFLICT (tenant_id, entity) DO UPDATE SET last_full_import_at = now(), "
                "last_attempt_at = now(), record_count = :n, last_error = NULL, updated_at = now()"
            ),
            {"t": tenant_id, "e": entity, "n": count},
        )
    else:
        conn.execute(
            text(
                "INSERT INTO sync_state (tenant_id, entity, last_attempt_at, last_error) "
                "VALUES (:t, :e, now(), :err) "
                "ON CONFLICT (tenant_id, entity) DO UPDATE SET last_attempt_at = now(), "
                "last_error = :err, updated_at = now()"
            ),
            {"t": tenant_id, "e": entity, "err": error},
        )


@dataclass(frozen=True)
class EntityState:
    entity: str
    record_count: int | None
    last_full_import_at: Any
    last_attempt_at: Any
    last_error: str | None


def import_state(conn: Connection) -> list[EntityState]:
    rows = conn.execute(
        text(
            "SELECT entity, record_count, last_full_import_at, last_attempt_at, last_error "
            "FROM sync_state WHERE entity IN ('customers', 'vendors', 'items') ORDER BY entity"
        )
    ).all()
    return [EntityState(*row) for row in rows]
