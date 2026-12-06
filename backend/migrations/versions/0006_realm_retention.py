"""Encrypt the QuickBooks company id; track when a company disconnected.

Revision ID: 0006_realm_retention
Revises: 0005_import
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "0006_realm_retention"
down_revision = "0005_import"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0006_realm_retention_up.sql")


def downgrade() -> None:
    run_sql_file("0006_realm_retention_down.sql")
