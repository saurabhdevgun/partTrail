"""Uploaded documents, sealed with the company key.

Revision ID: 0012_documents
Revises: 0011_own_database
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "0012_documents"
down_revision = "0011_own_database"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0012_documents_up.sql")


def downgrade() -> None:
    run_sql_file("0012_documents_down.sql")
