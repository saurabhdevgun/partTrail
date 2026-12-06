"""Deleting data copied from QuickBooks once a company has disconnected.

Intuit requires apps to keep QuickBooks data only while it serves the customer. PartTrail keeps
it for 30 days after a disconnect, so reconnecting by mistake loses nothing, then deletes it.
The owner can also delete it straight away. The audit log is kept: it records who did what,
not the books, and it is what proves the deletion happened.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import Connection, Engine, text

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


def due_for_purge(engine: Engine) -> list[tuple[UUID, str]]:
    """Companies whose QuickBooks link has been gone longer than the retention period.

    Runs on the operator connection (the daily job), which sees every company.
    """
    with engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT t.id, t.slug FROM qbo_connections c JOIN tenants t ON t.id = c.tenant_id "
                "WHERE c.status <> 'connected' AND c.disconnected_at < now() - :keep "
                "ORDER BY t.slug"
            ),
            {"keep": RETENTION},
        ).all()
    return [(row.id, row.slug) for row in rows]
