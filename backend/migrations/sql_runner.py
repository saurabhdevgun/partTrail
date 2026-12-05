"""Runs a migration SQL file from app/db/sql through the raw driver cursor.

Calling cursor.execute() with no parameters makes psycopg send the text untouched, so PL/pgSQL
bodies with $$, format('%I') and ::casts are safe, and the same file can be applied with psql.
It runs on Alembic's connection, inside the migration transaction.
"""

from pathlib import Path

from alembic import op

SQL_DIR = Path(__file__).resolve().parent.parent / "app" / "db" / "sql"


def run_sql_file(name: str) -> None:
    sql = (SQL_DIR / name).read_text(encoding="utf-8")
    driver_connection = op.get_bind().connection.driver_connection
    with driver_connection.cursor() as cursor:
        cursor.execute(sql)
