"""Keeping our copy current after the import: fetch only what changed in QuickBooks.

Triggered two ways:
- a QuickBooks webhook, within moments of a change (webhooks.py), and
- a job every 15 minutes, which catches anything a webhook missed (CLI `sync-changes`).

Each run asks QuickBooks for everything changed since the last run (one API call), with a few
minutes of overlap for clock differences; applying a change twice does no harm. If the last run
is older than QuickBooks keeps changes (30 days), or more than 1,000 records changed, it runs a
full import instead. Runs share the import lock, so an import and a sync never overlap.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import Engine, text

from app.core.logs import get_logger
from app.db.session import tenant_transaction
from app.quickbooks import importer
from app.quickbooks.client import QboClient

log = get_logger("parttrail.quickbooks.sync")

OVERLAP = timedelta(minutes=5)
LOOKBACK = timedelta(days=29)  # QuickBooks keeps 30 days of changes
CDC_LIMIT = 1000  # QuickBooks returns at most this many changed records per call
MAX_ROUNDS = 3  # follow-up runs for webhooks that arrive while a run is in progress

Mode = Literal["changes", "full", "not_imported"]


@dataclass(frozen=True)
class SyncResult:
    mode: Mode
    rounds: int
    results: list[importer.EntityResult]


@dataclass(frozen=True)
class _State:
    synced_up_to: datetime | None
    requested_at: datetime | None


def request_sync(engine: Engine, tenant_id: UUID) -> None:
    """Note that QuickBooks told us something changed. A run in progress picks this up."""
    with tenant_transaction(engine, tenant_id) as conn:
        conn.execute(
            text(
                "INSERT INTO sync_state (tenant_id, entity, change_requested_at) "
                "VALUES (:t, :e, now()) ON CONFLICT (tenant_id, entity) DO UPDATE SET "
                "change_requested_at = now(), updated_at = now()"
            ),
            {"t": tenant_id, "e": importer.CHANGES},
        )


def _state(engine: Engine, tenant_id: UUID) -> _State:
    with tenant_transaction(engine, tenant_id) as conn:
        row = conn.execute(
            text(
                "SELECT last_change_sync_at, change_requested_at FROM sync_state WHERE entity = :e"
            ),
            {"e": importer.CHANGES},
        ).one_or_none()
    return _State(row[0], row[1]) if row else _State(None, None)


def sync_changes(engine: Engine, tenant_id: UUID, client: QboClient) -> SyncResult:
    """Bring this company's copy up to date. Raises ImportBusy if an import or sync is running."""
    with importer.import_lock(engine, tenant_id):
        mode: Mode = "changes"
        results: list[importer.EntityResult] = []
        rounds = 0
        while rounds < MAX_ROUNDS:
            rounds += 1
            started = datetime.now(UTC)
            since = _state(engine, tenant_id).synced_up_to
            if since is None:
                return SyncResult("not_imported", rounds, [])  # no full import has finished yet
            try:
                if since < started - LOOKBACK:
                    mode = "full"
                    results += importer.import_locked(engine, tenant_id, client)
                else:
                    names = [entity.qbo_name for entity in importer.CHANGE_FEED]
                    changed = client.changes(names, since - OVERLAP)
                    if sum(len(records) for records in changed.values()) >= CDC_LIMIT:
                        mode = "full"
                        results += importer.import_locked(engine, tenant_id, client)
                    else:
                        results += importer.apply_changes(engine, tenant_id, changed)
                        importer.set_watermark(engine, tenant_id, started)
            except Exception as exc:
                _record_error(engine, tenant_id, exc)
                raise
            requested = _state(engine, tenant_id).requested_at
            if requested is None or requested < started:
                break
        log.info(
            "quickbooks.sync.done",
            extra={
                "mode": mode,
                "rounds": rounds,
                "changed": sum(r.fetched for r in results),
                "quickbooks_calls": client.calls["read"],
            },
        )
        return SyncResult(mode, rounds, results)


def _record_error(engine: Engine, tenant_id: UUID, exc: Exception) -> None:
    with tenant_transaction(engine, tenant_id) as conn:
        conn.execute(
            text("UPDATE sync_state SET last_error = :err, updated_at = now() WHERE entity = :e"),
            {"e": importer.CHANGES, "err": importer.describe(exc)},
        )
