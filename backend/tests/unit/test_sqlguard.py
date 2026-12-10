"""The checker for SQL the AI writes. The database layers behind it are tested in tests/db."""

from __future__ import annotations

import pytest

from app.ai import datasets
from app.ai.sqlguard import ROW_LIMIT, UnsafeSql, check, tokens
from app.auth.permissions import Role

ALL = datasets.ALL_VIEWS
EVERYTHING = sorted(ALL)
SALES = [v.name for v in datasets.allowed(Role.SALES)]


def ok(sql: str, allowed: list[str] = EVERYTHING) -> str:
    return check(sql, allowed, ALL)


def refused(sql: str, allowed: list[str] = EVERYTHING) -> str:
    with pytest.raises(UnsafeSql) as caught:
        check(sql, allowed, ALL)
    return str(caught.value)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name FROM customers",
        "select c.name, sum(s.total_home) AS sold FROM sales_docs s JOIN customers c "
        "ON c.id = s.customer_id WHERE s.txn_date >= '2026-11-01' GROUP BY c.name "
        "ORDER BY sold DESC",
        "WITH recent AS (SELECT * FROM sales_lines WHERE txn_date > '2026-01-01') "
        "SELECT p.part_number, count(*) FROM recent r JOIN parts p ON p.id = r.part_id "
        "GROUP BY 1",
        "SELECT name FROM customers WHERE name ILIKE '%O''Neil%'",
        "SELECT to_char(date_trunc('month', txn_date), 'YYYY-MM') AS month, "
        "round(sum(total_home), 2) FROM sales_docs GROUP BY 1",
        "SELECT part_number FROM parts WHERE qty_on_hand < reorder_point AND active",
        "SELECT CAST(total AS numeric(12, 2)), total::numeric(12,2) FROM sales_docs",
        "SELECT name, region, rank() OVER (PARTITION BY region ORDER BY name) FROM customers",
        "SELECT count(*) FILTER (WHERE balance > 0) FROM sales_docs",
        "SELECT name FROM customers WHERE id IN (SELECT customer_id FROM sales_docs)",
        "SELECT EXISTS (SELECT 1 FROM parts), coalesce(NULL, 1), 1.5e3, .5",
        "SELECT * FROM parts WHERE name ~* 'brake' OR name || 'x' <> 'y'",
        "SELECT 'set config; drop table' AS harmless_text",
        "SELECT name FROM customers;  ",
        "SELECT interval '30 days', date '2026-01-01'",
    ],
)
def test_accepts_ordinary_questions(sql: str) -> None:
    wrapped = ok(sql)
    assert wrapped.startswith("SELECT * FROM (\n")
    assert wrapped.endswith(f") AS answer LIMIT {ROW_LIMIT + 1}")
    assert ";" not in wrapped.split("\n")[1][-1:]


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("", "empty"),
        (";", "empty"),
        ("x" * 5000, "longer"),
        ("DELETE FROM customers", "single SELECT"),
        ("UPDATE parts SET qty_on_hand = 0", "single SELECT"),
        ("TABLE customers", "single SELECT"),
        ("SELECT 1; SELECT 2", "one statement"),
        ("SELECT name INTO copy_of FROM customers", "INTO is not allowed"),
        ("WITH x AS (DELETE FROM parts RETURNING *) SELECT * FROM x", "DELETE"),
        ("SELECT set_config('app.tenant_id', 'x', true)", "set_config() is not allowed"),
        ("SELECT current_setting('app.tenant_id')", "current_setting() is not allowed"),
        ("SELECT pg_sleep(10)", "pg_sleep is not available"),
        ("SELECT \"set_config\"('a', 'b', true)", "set_config() is not allowed"),
        ("SELECT pg_catalog.sum(total) FROM sales_docs", "pg_catalog"),
        ("SELECT x.sum(total) FROM sales_docs", "with a schema"),
        ("SELECT * FROM public.users", "public is not available"),
        ("SELECT * FROM information_schema.tables", "information_schema"),
        ("SELECT * FROM ai.parts", "ai is not available"),
        ("SELECT * FROM pg_roles", "pg_roles"),
        ("SELECT 'customers'::regclass", "regclass"),
        ("SELECT version()", "version() is not allowed"),
        ("SELECT name FROM customers -- hi", "comments"),
        ("SELECT name /* hi */ FROM customers", "comments"),
        ("SELECT $$x$$", "$ quoting"),
        ("SELECT E'\\x41'", "prefixed strings"),
        ("SELECT U&'\\0041'", "unicode escapes"),
        ("SELECT 'not closed", "not closed"),
        ("SELECT name FROM customers WHERE name = é", "unexpected character"),
        ("SELECT dblink('x', 'y')", "dblink() is not allowed"),
        ("SELECT lo_import('/etc/passwd')", "import"),
    ],
)
def test_refuses_anything_else(sql: str, reason: str) -> None:
    assert reason in refused(sql)


def test_a_role_only_sees_its_views() -> None:
    assert "expenses" not in " ".join(SALES)
    assert set(SALES) == {"parts", "customers", "sales_docs", "sales_lines"}
    assert ok("SELECT name FROM customers", SALES)
    assert "purchase_docs is not available to this person" in refused(
        "SELECT sum(total_home) FROM purchase_docs", SALES
    )
    assert "part_costs" in refused('SELECT * FROM "PART_COSTS"', SALES)


def test_tokens_lower_case_names_but_not_strings() -> None:
    kinds = [(t.kind, t.text) for t in tokens("SELECT \"Name\" FROM X WHERE a = 'Mixed'")]
    assert kinds == [
        ("word", "select"),
        ("quoted", "name"),
        ("word", "from"),
        ("word", "x"),
        ("word", "where"),
        ("word", "a"),
        ("symbol", "="),
        ("string", "'Mixed'"),
    ]


def test_views_are_described_for_the_model() -> None:
    text = datasets.describe(datasets.allowed(Role.OWNER))
    assert "sales_docs: Invoices" in text
    assert "  total_home: numeric" in text
    assert {v.name for v in datasets.allowed(Role.OWNER)} == ALL
    assert datasets.allowed(Role.VIEWER) == tuple(v for v in datasets.VIEWS if v.name == "parts")


def test_views_used_names_the_views_a_query_reads() -> None:
    from app.ai.sqlguard import views_used

    names = ["parts", "customers", "sales_docs", "sales_lines"]
    sql = 'SELECT c.name FROM customers c JOIN "sales_docs" d ON d.customer_id = c.id'
    assert views_used(sql, names) == ["customers", "sales_docs"]
    assert views_used("SELECT 'parts'", names) == []  # a string, not a view
    assert views_used("SELECT ' broken", names) == []
