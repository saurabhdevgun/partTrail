"""After a write to QuickBooks: read back, checked and kept in our tables.

Revision ID: 0015_verified
Revises: 0014_typed
Create Date: 2026-12-10
"""

from migrations.sql_runner import run_sql_file

revision = "0015_verified"
down_revision = "0014_typed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0015_verified_up.sql")


def downgrade() -> None:
    run_sql_file("0015_verified_down.sql")
