"""AI settings per company (off by default) and a record of every model call.

Revision ID: 0009_ai
Revises: 0008_company_timezone
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "0009_ai"
down_revision = "0008_company_timezone"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0009_ai_up.sql")


def downgrade() -> None:
    run_sql_file("0009_ai_down.sql")
