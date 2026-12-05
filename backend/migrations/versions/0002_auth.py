"""Login: sessions, invites, 2FA and lockout columns.

Revision ID: 0002_auth
Revises: 0001_initial
Create Date: 2026-12-04
"""

from migrations.sql_runner import run_sql_file

revision = "0002_auth"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0002_auth_up.sql")


def downgrade() -> None:
    run_sql_file("0002_auth_down.sql")
