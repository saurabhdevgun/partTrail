"""Each company in its own database: drop the cross-company lookups.

Revision ID: 0011_own_database
Revises: 0010_ai_reader
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "0011_own_database"
down_revision = "0010_ai_reader"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0011_own_database_up.sql")


def downgrade() -> None:
    run_sql_file("0011_own_database_down.sql")
