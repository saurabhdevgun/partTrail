"""QuickBooks connection: OAuth state values and connection details.

Revision ID: 0004_quickbooks
Revises: 0003_keys_audit
Create Date: 2026-12-05
"""

from migrations.sql_runner import run_sql_file

revision = "0004_quickbooks"
down_revision = "0003_keys_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0004_quickbooks_up.sql")


def downgrade() -> None:
    run_sql_file("0004_quickbooks_down.sql")
