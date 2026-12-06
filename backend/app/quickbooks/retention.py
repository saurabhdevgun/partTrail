"""Deleting data copied from QuickBooks once a company has disconnected.

Intuit requires apps to keep QuickBooks data only while it serves the customer. PartTrail keeps
it for 30 days after a disconnect, so reconnecting by mistake loses nothing, then deletes it.
The owner can also delete it straight away. The audit log is kept: it records who did what,
not the books, and it is what proves the deletion happened.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import Connection, Engine, text

from app.db.session import tenant_transaction
from app.quickbooks.connection import RETENTION

# Children before parents, so foreign keys never block a delete.
COPIED_TABLES = (
    "sales_lines",
    "sales_documents",
    "purchase_lines",
    "purchase_documents",
    "payments",
    "items",
    "customers",
    "vendors",
    "sync_state",
    "qbo_connections",
)


def purge(conn: Connection) -> dict[str, int]:
    """Delete everything copied from QuickBooks for the company of this tenant transaction."""
    counts: dict[str, int] = {}
    for table in COPIED_TABLES:
        # Table names come from the fixed list above; row-level security limits it to one company.
        counts[table] = int(conn.execute(text(f"DELETE FROM {table}")).rowcount)  # noqa: S608
    return counts


def due_for_purge(engine: Engine, tenant_id: UUID) -> bool:
    """Whether this company's QuickBooks link has been gone longer than the retention period.
    The daily job asks each company's database in turn."""
    with tenant_transaction(engine, tenant_id) as conn:
        return bool(
            conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM qbo_connections WHERE status <> 'connected' "
                    "AND disconnected_at < now() - :keep)"
                ),
                {"keep": RETENTION},
            ).scalar_one()
        )
