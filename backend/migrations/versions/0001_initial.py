"""Initial schema: tenants, users, QuickBooks mirror tables, audit log, row-level security.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-04
"""

from migrations.sql_runner import run_sql_file

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0001_initial_up.sql")


def downgrade() -> None:
    run_sql_file("0001_initial_down.sql")
