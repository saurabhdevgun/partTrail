"""The company directory: which database each company uses, its features, its QuickBooks link.

Revision ID: p0001_directory
Revises:
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "p0001_directory"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("platform/p0001_directory_up.sql")


def downgrade() -> None:
    run_sql_file("platform/p0001_directory_down.sql")
