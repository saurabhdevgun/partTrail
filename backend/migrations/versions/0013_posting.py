"""Accounts and tax codes from QuickBooks; document drafts and their posting.

Revision ID: 0013_posting
Revises: 0012_documents
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "0013_posting"
down_revision = "0012_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0013_posting_up.sql")


def downgrade() -> None:
    run_sql_file("0013_posting_down.sql")
