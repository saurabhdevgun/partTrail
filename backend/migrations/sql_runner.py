"""Runs a migration SQL file from app/db/sql through the raw driver.

exec_driver_sql sends the text untouched, so PL/pgSQL bodies with $$, %I and ::casts are safe,
and the same file can be applied by hand with psql.
"""

from pathlib import Path

from alembic import op

SQL_DIR = Path(__file__).resolve().parent.parent / "app" / "db" / "sql"


def run_sql_file(name: str) -> None:
    path = SQL_DIR / name
    op.get_bind().exec_driver_sql(path.read_text(encoding="utf-8"))
