"""After a write to QuickBooks: read it back, check it is what we sent, keep QuickBooks' copy.

QuickBooks' answer to a create is its word that the record was made. This goes one step
further: it fetches the record again, as any other reader would see it, and compares the facts
that matter with what was sent. Only then is the stored record copied into our own tables, so
what PartTrail shows is what QuickBooks holds, not what we asked for.

The facts compared are the ones QuickBooks must keep as given: who it is for, how many lines,
which parts or accounts and how many of each, and (when amounts were sent without tax) the line
amounts. Numbers QuickBooks fills in itself (document number, tax, totals with tax included)
are not compared: they are QuickBooks' to decide.

A digest of the sent facts is kept with the document, so a check that could not finish (a
timeout, QuickBooks busy) can be finished later by the change sync, or by the person pressing
"Check again", against the same facts.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text

from app.core.logs import get_logger
from app.db.session import tenant_transaction
from app.quickbooks import importer
from app.quickbooks.client import QboClient

log = get_logger("parttrail.documents")

DETAILS = (
    ("SalesItemLineDetail", "ItemRef"),
    ("ItemBasedExpenseLineDetail", "ItemRef"),
    ("AccountBasedExpenseLineDetail", "AccountRef"),
)
NOT_READ_BACK = (
    "QuickBooks accepted it, but we couldn't read it back to check yet. "
    "We'll check again at the next sync."
)
NOT_FOUND = (
    "QuickBooks accepted it, but it wasn't there when we read it back. "
    "Check QuickBooks before sending it again."
)
DIFFERENT = "What QuickBooks stored is different from what was sent. Please compare it there."
NOT_KEPT = "QuickBooks has it, but it couldn't be saved in PartTrail yet. The next sync brings it."


@dataclass(frozen=True)
class Check:
    digest: str
    problem: str | None  # None: confirmed in QuickBooks and saved in PartTrail

    @property
    def confirmed(self) -> bool:
        return self.problem is None


def _ref(record: dict[str, Any], *names: str) -> str | None:
    for name in names:
        value = record.get(name)
        if isinstance(value, dict) and value.get("value") is not None:
            return str(value["value"])
    return None


def _number(value: Any) -> str:
    try:
        return f"{float(value):.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return ""


def _amount(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def facts(entity: str, record: dict[str, Any]) -> dict[str, Any]:
    """What must be the same in what was sent and what QuickBooks stored."""
    if entity == "Item":
        return {
            "name": str(record.get("Name", "")).strip(),
            "sku": str(record.get("Sku") or "").strip(),
            "type": record.get("Type"),
        }
    lines = []
    total = 0.0
    for line in record.get("Line") or []:
        if not isinstance(line, dict):
            continue
        for detail, ref in DETAILS:
            found = line.get(detail)
            if isinstance(found, dict):
                lines.append([_ref(found, ref) or "", _number(found.get("Qty", ""))])
                total += _amount(line.get("Amount"))
                break
    out: dict[str, Any] = {
        "party": _ref(record, "CustomerRef", "VendorRef", "EntityRef"),
        "lines": sorted(lines),
    }
    if record.get("GlobalTaxCalculation") != "TaxInclusive":
        out["amount"] = f"{total:.2f}"
    return out


def digest(entity: str, sent: list[dict[str, Any]]) -> str:
    every = sorted(json.dumps(facts(entity, r), sort_keys=True) for r in sent)
    return hashlib.sha256(json.dumps([entity, every]).encode()).hexdigest()


def _kept_by_us(engine: Engine, tenant_id: UUID, entity: str, ids: list[str]) -> bool:
    """Are these records in our own tables now?"""
    found = next((e for e in importer.EVERYTHING if e.qbo_name == entity), None)
    if found is None:
        return False
    kind = f" AND {found.kind_column} = :k" if found.kind_column else ""
    with tenant_transaction(engine, tenant_id) as conn:
        count = conn.execute(
            text(
                f"SELECT count(*) FROM {found.table} "  # noqa: S608 - names from our own list
                f"WHERE qbo_id = ANY(:ids){kind}"
            ),
            {"ids": ids, "k": found.kind},
        ).scalar_one()
    return int(count) == len(set(ids))


def confirm(
    engine: Engine,
    client: QboClient,
    tenant_id: UUID,
    entity: str,
    ids: list[str],
    expected: str,
    answered: list[dict[str, Any]] | None = None,
) -> Check:
    """Read the records back from QuickBooks, compare with the facts sent, and keep QuickBooks'
    stored copy in our tables. Never raises: the write itself has already happened."""
    try:
        stored = client.records(entity, ids)
    except Exception as exc:  # noqa: BLE001 - checked again later
        log.warning("documents.read_back_failed", extra={"error": type(exc).__name__})
        if answered:  # QuickBooks' own answer to the create: better than nothing until checked
            _keep(engine, tenant_id, entity, answered)
        return Check(expected, NOT_READ_BACK)
    by_id = {str(r.get("Id")): r for r in stored}
    if any(i not in by_id for i in ids):
        log.error("documents.read_back_missing", extra={"entity": entity, "count": len(ids)})
        return Check(expected, NOT_FOUND)
    if not _keep(engine, tenant_id, entity, [by_id[i] for i in ids]):
        return Check(expected, NOT_KEPT)
    if digest(entity, [by_id[i] for i in ids]) != expected:
        log.error("documents.read_back_different", extra={"entity": entity})
        return Check(expected, DIFFERENT)
    if not _kept_by_us(engine, tenant_id, entity, ids):
        return Check(expected, NOT_KEPT)
    return Check(expected, None)


def _keep(engine: Engine, tenant_id: UUID, entity: str, records: list[dict[str, Any]]) -> bool:
    try:
        importer.apply_changes(engine, tenant_id, {entity: records})
    except Exception as exc:  # noqa: BLE001 - the sync brings it in later
        log.warning("documents.keep_failed", extra={"error": type(exc).__name__})
        return False
    return True


def recheck(engine: Engine, client: QboClient, tenant_id: UUID, doc_id: UUID) -> Check | None:
    """Finish the check of a posted document. None if there is nothing to check."""
    with tenant_transaction(engine, tenant_id) as conn:
        row = conn.execute(
            text(
                "SELECT qbo_type, qbo_ids, verify_digest FROM documents "
                "WHERE id = :i AND post_status = 'posted' AND verified_at IS NULL"
            ),
            {"i": doc_id},
        ).one_or_none()
    if row is None or not row.qbo_ids or not row.verify_digest:
        return None
    found = confirm(engine, client, tenant_id, row.qbo_type, list(row.qbo_ids), row.verify_digest)
    save(engine, tenant_id, doc_id, found)
    return found


def save(engine: Engine, tenant_id: UUID, doc_id: UUID, found: Check) -> None:
    with tenant_transaction(engine, tenant_id) as conn:
        conn.execute(
            text(
                "UPDATE documents SET verify_digest = :d, verify_note = :n, "
                "verified_at = CASE WHEN CAST(:n AS text) IS NULL THEN now() END WHERE id = :i"
            ),
            {"i": doc_id, "d": found.digest, "n": found.problem},
        )


def recheck_all(engine: Engine, client: QboClient, tenant_id: UUID, limit: int = 50) -> int:
    """Finish every check left open (run after each change sync). Returns how many confirmed."""
    with tenant_transaction(engine, tenant_id) as conn:
        waiting = (
            conn.execute(
                text(
                    "SELECT id FROM documents WHERE post_status = 'posted' "
                    "AND verified_at IS NULL AND verify_digest IS NOT NULL "
                    "ORDER BY posted_at LIMIT :n"
                ),
                {"n": limit},
            )
            .scalars()
            .all()
        )
    done = 0
    for doc_id in waiting:
        found = recheck(engine, client, tenant_id, doc_id)
        done += bool(found and found.confirmed)
    return done
