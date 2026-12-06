"""Change sync: note when QuickBooks reported a change.

Revision ID: 0007_change_sync
Revises: 0006_realm_retention
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "0007_change_sync"
down_revision = "0006_realm_retention"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0007_change_sync_up.sql")


def downgrade() -> None:
    run_sql_file("0007_change_sync_down.sql")
