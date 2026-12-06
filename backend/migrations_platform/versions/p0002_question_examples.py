"""Example questions and their embeddings for the question filter (pgvector).

Revision ID: p0002_question_examples
Revises: p0001_directory
Create Date: 2026-12-06
"""

from migrations.sql_runner import run_sql_file

revision = "p0002_question_examples"
down_revision = "p0001_directory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("platform/p0002_question_examples_up.sql")


def downgrade() -> None:
    run_sql_file("platform/p0002_question_examples_down.sql")
