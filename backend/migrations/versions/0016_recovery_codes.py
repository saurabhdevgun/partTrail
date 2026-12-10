"""One-time recovery codes for signing in without the authenticator app.

Revision ID: 0016_recovery_codes
Revises: 0015_verified
Create Date: 2026-12-09
"""

from migrations.sql_runner import run_sql_file

revision = "0016_recovery_codes"
down_revision = "0015_verified"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0016_recovery_codes_up.sql")


def downgrade() -> None:
    run_sql_file("0016_recovery_codes_down.sql")
