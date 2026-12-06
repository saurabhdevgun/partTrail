"""Companies can't reach each other.

The main wall is the database itself: each company has its own database and a login that can
open that one only. Row-level security stays on inside each database as a second net; the tests
below the line check it in one database that also holds a stray second company, the situation
it exists to contain.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.exc import DBAPIError, OperationalError

from app.companies import CompanyDatabases, company_url
from app.core.config import Settings
from app.db.session import no_tenant_transaction, tenant_transaction

from .conftest import TENANT_TABLES, SeededTenant, seed_rows, seed_tenant

pytestmark = pytest.mark.db


# ---------------------------------------------------------------------------------------------
# Separate databases
# ---------------------------------------------------------------------------------------------


def test_each_company_has_its_own_database(tenant_a: SeededTenant, tenant_b: SeededTenant) -> None:
    names = {tenant_a.db_name, tenant_b.db_name}
    with tenant_a.engine.connect() as a, tenant_b.engine.connect() as b:
        users = {
            a.execute(text("SELECT session_user")).scalar_one(),
            b.execute(text("SELECT session_user")).scalar_one(),
        }
    assert len(names) == 2 and len(users) == 2
    assert names == users  # each login is named after its database


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_no_other_companys_rows_exist_in_a_database(
    tenant_a: SeededTenant, tenant_b: SeededTenant, table: str
) -> None:
    with tenant_a.admin.connect() as conn:  # the admin sees past row-level security
        foreign = conn.execute(
            text(f"SELECT count(*) FROM {table} WHERE tenant_id <> :a"),  # noqa: S608
            {"a": tenant_a.id},
        ).scalar_one()
    assert foreign == 0


def _connect_as(settings: Settings, login_of: SeededTenant, database: str) -> None:
    url = company_url(settings, login_of.record).set(database=database)
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    finally:
        engine.dispose()


def test_a_company_login_cannot_open_another_companys_database(
    settings: Settings, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    other = tenant_b.db_name
    with pytest.raises(OperationalError, match="permission denied for database"):
        _connect_as(settings, tenant_a, other)


def test_a_company_login_cannot_open_the_platform_database(
    settings: Settings, engine: Engine, tenant_a: SeededTenant
) -> None:
    with engine.connect() as conn:
        platform = conn.execute(text("SELECT current_database()")).scalar_one()
    with pytest.raises(OperationalError, match="permission denied for database"):
        _connect_as(settings, tenant_a, platform)


def test_a_wrong_password_is_refused(settings: Settings, tenant_a: SeededTenant) -> None:
    url = company_url(settings, tenant_a.record).set(password="guess")
    engine = create_engine(url, poolclass=pool.NullPool)
    with pytest.raises(OperationalError, match="password authentication failed"):
        engine.connect()


def test_pools_are_per_company(
    databases: CompanyDatabases, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    assert tenant_a.engine is not tenant_b.engine
    assert databases.engine(tenant_a.record) is tenant_a.engine


# ---------------------------------------------------------------------------------------------
# Row-level security, the second net, in one database holding a stray second company
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shared:
    home: SeededTenant
    stray: SeededTenant


@pytest.fixture(scope="module")
def shared(settings: Settings, databases: CompanyDatabases) -> Shared:
    home = seed_tenant(settings, databases, "Home Parts")
    slug = f"stray-{uuid.uuid4().hex[:8]}"
    with no_tenant_transaction(home.engine) as conn:
        stray_id = conn.execute(
            text("SELECT create_tenant(:s, 'Stray Parts')"), {"s": slug}
        ).scalar_one()
    stray = seed_rows(home.engine, home.admin, stray_id, slug, "Stray Parts")
    return Shared(home, stray)


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_tenant_sees_only_its_own_rows(shared: Shared, table: str) -> None:
    with tenant_transaction(shared.home.engine, shared.home.id) as conn:
        own = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()  # noqa: S608
        foreign = conn.execute(
            text(f"SELECT count(*) FROM {table} WHERE tenant_id <> :a"),  # noqa: S608
            {"a": shared.home.id},
        ).scalar_one()
    assert own >= 1
    assert foreign == 0


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_no_tenant_set_means_no_rows(shared: Shared, table: str) -> None:
    with no_tenant_transaction(shared.home.engine) as conn:
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0  # noqa: S608


def test_tenants_table_shows_only_own_tenant(shared: Shared) -> None:
    with tenant_transaction(shared.home.engine, shared.home.id) as conn:
        ids = conn.execute(text("SELECT id FROM tenants")).scalars().all()
    assert ids == [shared.home.id]


def test_cannot_insert_rows_for_another_tenant(shared: Shared) -> None:
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        tenant_transaction(shared.home.engine, shared.home.id) as conn,
    ):
        conn.execute(
            text("INSERT INTO items (tenant_id, name) VALUES (:b, 'planted')"),
            {"b": shared.stray.id},
        )


def test_cannot_update_or_delete_another_tenants_rows(shared: Shared) -> None:
    with tenant_transaction(shared.home.engine, shared.home.id) as conn:
        updated = conn.execute(
            text("UPDATE items SET name = 'hacked' WHERE id = :i"), {"i": shared.stray.item_id}
        )
        deleted = conn.execute(
            text("DELETE FROM customers WHERE id = :c"), {"c": shared.stray.customer_id}
        )
        assert updated.rowcount == 0
        assert deleted.rowcount == 0
    with tenant_transaction(shared.home.engine, shared.stray.id) as conn:
        name = conn.execute(
            text("SELECT name FROM items WHERE id = :i"), {"i": shared.stray.item_id}
        ).scalar_one()
        still_there = conn.execute(
            text("SELECT count(*) FROM customers WHERE id = :c"), {"c": shared.stray.customer_id}
        ).scalar_one()
    assert name == "Stray Parts part"
    assert still_there == 1


def test_cannot_move_a_row_into_another_tenant(shared: Shared) -> None:
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        tenant_transaction(shared.home.engine, shared.home.id) as conn,
    ):
        conn.execute(
            text("UPDATE items SET tenant_id = :b WHERE id = :i"),
            {"b": shared.stray.id, "i": shared.home.item_id},
        )


def test_cannot_reference_another_tenants_part(shared: Shared) -> None:
    with (
        pytest.raises(DBAPIError, match="foreign key"),
        tenant_transaction(shared.home.engine, shared.home.id) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO sales_lines (tenant_id, document_id, item_id, amount) "
                "VALUES (:a, :d, :i, 1)"
            ),
            {"a": shared.home.id, "d": shared.home.sales_doc_id, "i": shared.stray.item_id},
        )


def test_cannot_reference_another_tenants_customer(shared: Shared) -> None:
    with (
        pytest.raises(DBAPIError, match="foreign key"),
        tenant_transaction(shared.home.engine, shared.home.id) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO sales_documents (tenant_id, doc_type, customer_id, txn_date) "
                "VALUES (:a, 'invoice', :c, '2026-12-01')"
            ),
            {"a": shared.home.id, "c": shared.stray.customer_id},
        )


def test_views_only_show_own_tenant(shared: Shared) -> None:
    with tenant_transaction(shared.home.engine, shared.home.id) as conn:
        for view in ("v_price_history", "v_last_customer_price"):
            tenants = (
                conn.execute(text(f"SELECT DISTINCT tenant_id FROM {view}")).scalars().all()  # noqa: S608
            )
            assert tenants == [shared.home.id]


def test_malformed_tenant_setting_fails_closed(shared: Shared) -> None:
    with pytest.raises(DBAPIError, match="uuid"), shared.home.admin.begin() as conn:
        conn.exec_driver_sql("SET LOCAL ROLE parttrail_app")
        conn.execute(text("SELECT set_config('app.tenant_id', 'not-a-uuid', true)"))
        conn.execute(text("SELECT count(*) FROM items"))


def test_tenant_setting_does_not_leak_between_transactions(shared: Shared) -> None:
    with shared.home.admin.connect() as conn:
        with conn.begin():
            conn.exec_driver_sql("SET LOCAL ROLE parttrail_app")
            conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(shared.home.id)}
            )
        with conn.begin():
            conn.exec_driver_sql("SET LOCAL ROLE parttrail_app")
            assert conn.execute(text("SELECT count(*) FROM items")).scalar_one() == 0


def test_app_cannot_insert_tenants_directly(shared: Shared) -> None:
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        no_tenant_transaction(shared.home.engine) as conn,
    ):
        conn.execute(text("INSERT INTO tenants (slug, name) VALUES ('sneaky', 'Sneaky')"))


def test_audit_log_cannot_be_changed_by_the_app(shared: Shared) -> None:
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        tenant_transaction(shared.home.engine, shared.home.id) as conn,
    ):
        conn.execute(text("UPDATE audit_log SET action = 'tampered'"))


def test_audit_log_cannot_be_changed_even_by_the_owner(shared: Shared) -> None:
    with pytest.raises(DBAPIError, match="append-only"), shared.home.admin.begin() as conn:
        conn.execute(text("DELETE FROM audit_log WHERE tenant_id = :a"), {"a": shared.home.id})


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT email FROM customers",
        "SELECT qbo_id FROM sales_documents",
        "SELECT memo FROM purchase_documents",
        "SELECT * FROM users",
        "SELECT * FROM ai_settings",
        "SELECT * FROM tenant_keys",
        "SELECT * FROM documents",
    ],
)
def test_ai_reader_role_cannot_read_private_columns(shared: Shared, sql: str) -> None:
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        tenant_transaction(shared.home.engine, shared.home.id, role="parttrail_ai_reader") as conn,
    ):
        conn.execute(text(sql))


def test_ai_reader_role_sees_one_company(shared: Shared) -> None:
    with tenant_transaction(shared.home.engine, shared.home.id, role="parttrail_ai_reader") as conn:
        ids = conn.execute(text("SELECT id FROM ai.customers")).scalars().all()
    assert shared.home.customer_id in ids and shared.stray.customer_id not in ids
