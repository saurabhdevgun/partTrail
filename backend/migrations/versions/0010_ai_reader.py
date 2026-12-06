"""Read-only views for the AI assistant, and the reader role's column grants.

Revision ID: 0010_ai_reader
Revises: 0009_ai
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "0010_ai_reader"
down_revision = "0009_ai"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0010_ai_reader_up.sql")


def downgrade() -> None:
    run_sql_file("0010_ai_reader_down.sql")
