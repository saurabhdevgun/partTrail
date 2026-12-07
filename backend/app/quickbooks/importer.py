"""Full import from QuickBooks into our database: names and parts first, then every transaction.

- Reads every record page by page (1,000 per QuickBooks call), inactive names included.
- Writes in batches, each in its own tenant transaction, so a large company never holds one
  long transaction open and a failure keeps what was already saved.
- Upserts on the QuickBooks id, so running it again updates rows instead of duplicating them.
  A transaction's lines are replaced as a whole each time.
- Transactions deleted in QuickBooks are removed here once a full pass has finished
  (QuickBooks deletes transactions outright; names are only ever made inactive).
- Only one import per company runs at a time (a Postgres advisory lock, which works across
  every app server).
- Records the outcome per kind of record in sync_state, which the settings page shows.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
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
CHANGES = "changes"  # the sync_state row that holds the change-sync watermark


class ImportBusy(Exception):
    """Another import for this company is still running."""


@dataclass(frozen=True)
class Ref:
    """A QuickBooks reference in a mapped row, swapped for the id of our matching row."""

    source: str  # key in the mapped row, e.g. "customer_qbo_id"
    column: str  # our column, e.g. "customer_id"
    table: str  # where to look it up, e.g. "customers"


CUSTOMER = Ref("customer_qbo_id", "customer_id", "customers")
VENDOR = Ref("vendor_qbo_id", "vendor_id", "vendors")


@dataclass(frozen=True)
class Lines:
    table: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class Entity:
    key: str  # the sync_state entity name
    qbo_name: str
    table: str
    to_row: Callable[[dict[str, Any]], mapping.Row | None]
    columns: tuple[str, ...]
    kind_column: str | None = None  # e.g. doc_type: part of the unique key and of reconcile
    kind: str | None = None
    refs: tuple[Ref, ...] = ()
    lines: Lines | None = None
    # QuickBooks' change feed (CDC) doesn't cover every kind; the rest refresh on full imports.
    in_changes: bool = True

    @property
    def is_transaction(self) -> bool:
        return self.kind_column is not None


SALES_LINES = Lines("sales_lines", mapping.SALES_LINE_COLUMNS)
PURCHASE_LINES = Lines("purchase_lines", mapping.PURCHASE_LINE_COLUMNS)


def _sales(key: str, qbo_name: str, doc_type: str) -> Entity:
    return Entity(
        key,
        qbo_name,
        "sales_documents",
        partial(mapping.sales_document, doc_type=doc_type),
        mapping.SALES_DOC_COLUMNS,
        kind_column="doc_type",
        kind=doc_type,
        refs=(CUSTOMER,),
        lines=SALES_LINES,
    )


def _purchase(key: str, qbo_name: str, doc_type: str) -> Entity:
    return Entity(
        key,
        qbo_name,
        "purchase_documents",
        partial(mapping.purchase_document, doc_type=doc_type),
        mapping.PURCHASE_DOC_COLUMNS,
        kind_column="doc_type",
        kind=doc_type,
        refs=(VENDOR,),
        lines=PURCHASE_LINES,
    )


def _payment(key: str, qbo_name: str, payment_type: str) -> Entity:
    return Entity(
        key,
        qbo_name,
        "payments",
        partial(mapping.payment, payment_type=payment_type),
        mapping.PAYMENT_COLUMNS,
        kind_column="payment_type",
        kind=payment_type,
        refs=(CUSTOMER, VENDOR),
    )


MASTER_DATA = (
    Entity("accounts", "Account", "accounts", mapping.account, mapping.ACCOUNT_COLUMNS),
    Entity(
        "tax_codes",
        "TaxCode",
        "tax_codes",
        mapping.tax_code,
        mapping.TAX_CODE_COLUMNS,
        in_changes=False,
    ),
    Entity("customers", "Customer", "customers", mapping.customer, mapping.CUSTOMER_COLUMNS),
    Entity("vendors", "Vendor", "vendors", mapping.vendor, mapping.VENDOR_COLUMNS),
    Entity("items", "Item", "items", mapping.item, mapping.ITEM_COLUMNS),
)
TRANSACTIONS = (
    _sales("invoices", "Invoice", "invoice"),
    _sales("sales_receipts", "SalesReceipt", "sales_receipt"),
    _sales("credit_memos", "CreditMemo", "credit_memo"),
    _purchase("bills", "Bill", "bill"),
    _purchase("expenses", "Purchase", "expense"),
    _purchase("vendor_credits", "VendorCredit", "vendor_credit"),
    _payment("customer_payments", "Payment", "customer_payment"),
    _payment("bill_payments", "BillPayment", "bill_payment"),
)
# Names and parts first, so transactions can link to them.
EVERYTHING = MASTER_DATA + TRANSACTIONS
ENTITY_KEYS = tuple(e.key for e in EVERYTHING)
CHANGE_FEED = tuple(e for e in EVERYTHING if e.in_changes)


@dataclass(frozen=True)
class EntityResult:
    entity: str
    fetched: int
    inserted: int
    updated: int
    skipped: int
    removed: int = 0


# Table and column names below come only from the fixed entity lists above, never from input.


def upsert_sql(entity: Entity) -> str:
    columns = ", ".join(entity.columns)
    values = ", ".join(f":{c}" for c in entity.columns)
    keys = ("qbo_id", entity.kind_column)
    conflict = ", ".join(c for c in ("tenant_id", entity.kind_column, "qbo_id") if c)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in entity.columns if c not in keys)
    return (
        f"INSERT INTO {entity.table} (tenant_id, {columns}) "  # noqa: S608
        f"VALUES (:tenant_id, {values}) "
        f"ON CONFLICT ({conflict}) DO UPDATE SET {updates}, updated_at = now() "
        "RETURNING id, (xmax = 0) AS inserted"
    )


def lines_sql(lines: Lines) -> tuple[str, str]:
    columns = ", ".join(lines.columns)
    values = ", ".join(f":{c}" for c in lines.columns)
    delete = f"DELETE FROM {lines.table} WHERE document_id = :document_id"  # noqa: S608
    insert = (
        f"INSERT INTO {lines.table} (tenant_id, document_id, {columns}) "  # noqa: S608
        f"VALUES (:tenant_id, :document_id, {values})"
    )
    return delete, insert


def reconcile_sql(entity: Entity) -> str:
    return (
        f"DELETE FROM {entity.table} WHERE {entity.kind_column} = :kind "  # noqa: S608
        "AND qbo_id IS NOT NULL AND NOT (qbo_id = ANY(:seen))"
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


def is_running(engine: Engine, tenant_id: UUID) -> bool:
    try:
        with import_lock(engine, tenant_id):
            return False
    except ImportBusy:
        return True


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


def import_all(
    engine: Engine,
    tenant_id: UUID,
    client: QboClient,
    *,
    entities: tuple[Entity, ...] = EVERYTHING,
    batch_size: int = BATCH_SIZE,
) -> list[EntityResult]:
    with import_lock(engine, tenant_id):
        return import_locked(engine, tenant_id, client, entities=entities, batch_size=batch_size)


def import_locked(
    engine: Engine,
    tenant_id: UUID,
    client: QboClient,
    *,
    entities: tuple[Entity, ...] = EVERYTHING,
    batch_size: int = BATCH_SIZE,
) -> list[EntityResult]:
    """The full import, for a caller that already holds the import lock."""
    started = datetime.now(UTC)
    home_currency = _home_currency(engine, tenant_id)
    results = []
    for entity in entities:
        records = client.query_all(entity.qbo_name, include_inactive=not entity.is_transaction)
        result = _run(engine, tenant_id, entity, records, home_currency, batch_size, full=True)
        _record(engine, tenant_id, entity.key, count=result.fetched - result.skipped)
        results.append(result)
    if entities == EVERYTHING:
        # Changes made in QuickBooks from now on are picked up by the change sync.
        set_watermark(engine, tenant_id, started)
    return results


def apply_changes(
    engine: Engine,
    tenant_id: UUID,
    changed: dict[str, list[dict[str, Any]]],
) -> list[EntityResult]:
    """Apply records QuickBooks reported as changed (created, updated or deleted)."""
    home_currency = _home_currency(engine, tenant_id)
    results = []
    for entity in EVERYTHING:  # names and parts first, so new transactions can link to them
        records = changed.get(entity.qbo_name) or []
        if records:
            results.append(
                _run(engine, tenant_id, entity, records, home_currency, BATCH_SIZE, full=False)
            )
    return results


def _run(
    engine: Engine,
    tenant_id: UUID,
    entity: Entity,
    records: Iterable[Any],
    home_currency: str,
    batch_size: int,
    *,
    full: bool,
) -> EntityResult:
    run = _Run(engine, tenant_id, entity, batch_size, home_currency)
    try:
        result = run.go(records, full=full)
    except Exception as exc:
        _record(engine, tenant_id, entity.key, error=describe(exc))
        log.warning(
            "quickbooks.import.failed",
            extra={"entity": entity.key, "error": type(exc).__name__},
        )
        raise
    log.info("quickbooks.import.done", extra={**vars(result), "full": full})
    return result


def _home_currency(engine: Engine, tenant_id: UUID) -> str:
    with tenant_transaction(engine, tenant_id) as conn:
        currency: str = conn.execute(
            text("SELECT home_currency FROM tenants WHERE id = :t"), {"t": tenant_id}
        ).scalar_one()
    return currency


def set_watermark(engine: Engine, tenant_id: UUID, moment: datetime) -> None:
    """Remember the time up to which this company's data is known to be current."""
    with tenant_transaction(engine, tenant_id) as conn:
        conn.execute(
            text(
                "INSERT INTO sync_state (tenant_id, entity, last_change_sync_at) "
                "VALUES (:t, :e, :m) ON CONFLICT (tenant_id, entity) DO UPDATE SET "
                "last_change_sync_at = :m, last_error = NULL, updated_at = now()"
            ),
            {"t": tenant_id, "e": CHANGES, "m": moment},
        )


@dataclass
class _Run:
    engine: Engine
    tenant_id: UUID
    entity: Entity
    batch_size: int
    home_currency: str
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    seen: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    batch: list[mapping.Row] = field(default_factory=list)
    lookups: dict[str, dict[str, UUID]] = field(default_factory=dict)

    def go(self, records: Iterable[Any], *, full: bool) -> EntityResult:
        entity = self.entity
        for table in {ref.table for ref in entity.refs} | ({"items"} if entity.lines else set()):
            self.lookups[table] = self._lookup(table)
        for record in records:
            self.fetched += 1
            if not isinstance(record, dict):
                self.skipped += 1
                continue
            qbo_id = mapping.text_value(record.get("Id"), mapping.SHORT_MAX)
            if qbo_id and record.get("status") == "Deleted":  # only change sync reports these
                self.deleted.append(qbo_id)
                continue
            if qbo_id:
                self.seen.append(qbo_id)  # even if skipped below: never delete what we can't read
            row = entity.to_row(record)
            if row is None:
                self.skipped += 1
                continue
            self.batch.append(row)
            if len(self.batch) >= self.batch_size:
                self._flush()
        if self.batch:
            self._flush()
        removed = self._delete() if self.deleted else 0
        if full and entity.is_transaction:
            removed += self._reconcile()
        return EntityResult(
            entity.key, self.fetched, self.inserted, self.updated, self.skipped, removed
        )

    def _lookup(self, table: str) -> dict[str, UUID]:
        with tenant_transaction(self.engine, self.tenant_id) as conn:
            rows = conn.execute(
                text(f"SELECT qbo_id, id FROM {table} WHERE qbo_id IS NOT NULL")  # noqa: S608
            ).all()
        return {qbo_id: row_id for qbo_id, row_id in rows}

    def _resolve(self, row: mapping.Row) -> mapping.Row:
        for ref in self.entity.refs:
            qbo_id = row.pop(ref.source, None)
            row[ref.column] = self.lookups[ref.table].get(qbo_id) if qbo_id else None
        if "currency" in row and row["currency"] is None:
            row["currency"] = self.home_currency
        return row

    def _line(self, document_id: UUID, line: mapping.Row) -> mapping.Row:
        item_qbo_id = line.pop("item_qbo_id", None)
        line["item_id"] = self.lookups["items"].get(item_qbo_id) if item_qbo_id else None
        return {"tenant_id": self.tenant_id, "document_id": document_id, **line}

    def _flush(self) -> None:
        upsert = text(upsert_sql(self.entity))
        line_sql = lines_sql(self.entity.lines) if self.entity.lines else None
        with tenant_transaction(self.engine, self.tenant_id) as conn:
            for row in self.batch:
                lines = row.pop("lines", [])
                params = {"tenant_id": self.tenant_id, **self._resolve(row)}
                document_id, inserted = conn.execute(upsert, params).one()
                if inserted:
                    self.inserted += 1
                else:
                    self.updated += 1
                if line_sql is None:
                    continue
                delete, insert = line_sql
                if not inserted:
                    conn.execute(text(delete), {"document_id": document_id})
                if lines:
                    conn.execute(text(insert), [self._line(document_id, x) for x in lines])
        self.batch.clear()

    def _delete(self) -> int:
        """Transactions deleted in QuickBooks go; names cannot be deleted there, only merged
        away or hidden, and old documents still point at them, so they are made inactive."""
        entity = self.entity
        with tenant_transaction(self.engine, self.tenant_id) as conn:
            if entity.is_transaction:
                sql = (
                    f"DELETE FROM {entity.table} WHERE {entity.kind_column} = :kind "  # noqa: S608
                    "AND qbo_id = ANY(:ids)"
                )
            else:
                sql = (
                    f"UPDATE {entity.table} SET active = false, updated_at = now() "  # noqa: S608
                    "WHERE qbo_id = ANY(:ids) AND active"
                )
            result = conn.execute(text(sql), {"kind": entity.kind, "ids": self.deleted})
        return int(result.rowcount)

    def _reconcile(self) -> int:
        if self.fetched == 0:
            # An empty answer is more likely a QuickBooks hiccup than every record deleted.
            log.warning("quickbooks.import.empty", extra={"entity": self.entity.key})
            return 0
        with tenant_transaction(self.engine, self.tenant_id) as conn:
            result = conn.execute(
                text(reconcile_sql(self.entity)), {"kind": self.entity.kind, "seen": self.seen}
            )
        return int(result.rowcount)


def describe(exc: Exception) -> str:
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
        if error is None:
            conn.execute(
                text(
                    "INSERT INTO sync_state (tenant_id, entity, last_full_import_at, "
                    "last_attempt_at, record_count, last_error) "
                    "VALUES (:t, :e, now(), now(), :n, NULL) "
                    "ON CONFLICT (tenant_id, entity) DO UPDATE SET last_full_import_at = now(), "
                    "last_attempt_at = now(), record_count = :n, last_error = NULL, "
                    "updated_at = now()"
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
    last_full_import_at: datetime | None
    last_attempt_at: datetime | None
    last_error: str | None


def import_state(conn: Connection) -> list[EntityState]:
    rows = conn.execute(
        text(
            "SELECT entity, record_count, last_full_import_at, last_attempt_at, last_error "
            "FROM sync_state WHERE entity = ANY(:keys)"
        ),
        {"keys": list(ENTITY_KEYS)},
    ).all()
    order = {key: i for i, key in enumerate(ENTITY_KEYS)}
    return sorted((EntityState(*row) for row in rows), key=lambda s: order[s.entity])
