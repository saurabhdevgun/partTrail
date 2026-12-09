"""Invoices, bills, expenses and new parts typed in by hand, without a file.

Revision ID: 0014_typed
Revises: 0013_posting
Create Date: 2026-12-09
"""

from migrations.sql_runner import run_sql_file

revision = "0014_typed"
down_revision = "0013_posting"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0014_typed_up.sql")


def downgrade() -> None:
    run_sql_file("0014_typed_down.sql")
