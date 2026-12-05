"""Per-company encryption keys and the tamper-evident audit log.

Revision ID: 0003_keys_audit
Revises: 0002_auth
Create Date: 2026-12-04
"""

from migrations.sql_runner import run_sql_file

revision = "0003_keys_audit"
down_revision = "0002_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0003_keys_audit_up.sql")


def downgrade() -> None:
    run_sql_file("0003_keys_audit_down.sql")
