"""Import bookkeeping: record counts and last attempt per entity.

Revision ID: 0005_import
Revises: 0004_quickbooks
Create Date: 2026-12-05
"""

from migrations.sql_runner import run_sql_file

revision = "0005_import"
down_revision = "0004_quickbooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0005_import_up.sql")


def downgrade() -> None:
    run_sql_file("0005_import_down.sql")
