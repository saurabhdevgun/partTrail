"""Each company's time zone, for "today" and "this month".

Revision ID: 0008_company_timezone
Revises: 0007_change_sync
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "0008_company_timezone"
down_revision = "0007_change_sync"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0008_company_timezone_up.sql")


def downgrade() -> None:
    run_sql_file("0008_company_timezone_down.sql")
