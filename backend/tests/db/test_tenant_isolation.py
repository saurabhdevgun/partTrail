"""Tenant A must never read, change or point at tenant B's data."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app.db.session import no_tenant_transaction, tenant_transaction

from .conftest import TENANT_TABLES, SeededTenant

pytestmark = pytest.mark.db


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_tenant_sees_only_its_own_rows(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant, table: str
) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        own = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()  # noqa: S608
        foreign = conn.execute(
            text(f"SELECT count(*) FROM {table} WHERE tenant_id <> :a"),  # noqa: S608
            {"a": tenant_a.id},
        ).scalar_one()
    assert own >= 1
    assert foreign == 0


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_no_tenant_set_means_no_rows(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant, table: str
) -> None:
    with no_tenant_transaction(engine) as conn:
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0  # noqa: S608


def test_tenants_table_shows_only_own_tenant(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        ids = conn.execute(text("SELECT id FROM tenants")).scalars().all()
    assert ids == [tenant_a.id]


def test_cannot_insert_rows_for_another_tenant(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        tenant_transaction(engine, tenant_a.id) as conn,
    ):
        conn.execute(
            text("INSERT INTO items (tenant_id, name) VALUES (:b, 'planted')"), {"b": tenant_b.id}
        )


def test_cannot_update_or_delete_another_tenants_rows(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        updated = conn.execute(
            text("UPDATE items SET name = 'hacked' WHERE id = :i"), {"i": tenant_b.item_id}
        )
        deleted = conn.execute(
            text("DELETE FROM customers WHERE id = :c"), {"c": tenant_b.customer_id}
        )
        assert updated.rowcount == 0
        assert deleted.rowcount == 0
    with tenant_transaction(engine, tenant_b.id) as conn:
        name = conn.execute(
            text("SELECT name FROM items WHERE id = :i"), {"i": tenant_b.item_id}
        ).scalar_one()
        still_there = conn.execute(
            text("SELECT count(*) FROM customers WHERE id = :c"), {"c": tenant_b.customer_id}
        ).scalar_one()
    assert name == "Bolt Parts part"
    assert still_there == 1


def test_cannot_move_a_row_into_another_tenant(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        tenant_transaction(engine, tenant_a.id) as conn,
    ):
        conn.execute(
            text("UPDATE items SET tenant_id = :b WHERE id = :i"),
            {"b": tenant_b.id, "i": tenant_a.item_id},
        )


def test_cannot_reference_another_tenants_part(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    with (
        pytest.raises(DBAPIError, match="foreign key"),
        tenant_transaction(engine, tenant_a.id) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO sales_lines (tenant_id, document_id, item_id, amount) "
                "VALUES (:a, :d, :i, 1)"
            ),
            {"a": tenant_a.id, "d": tenant_a.sales_doc_id, "i": tenant_b.item_id},
        )


def test_cannot_reference_another_tenants_customer(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    with (
        pytest.raises(DBAPIError, match="foreign key"),
        tenant_transaction(engine, tenant_a.id) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO sales_documents (tenant_id, doc_type, customer_id, txn_date) "
                "VALUES (:a, 'invoice', :c, '2026-12-01')"
            ),
            {"a": tenant_a.id, "c": tenant_b.customer_id},
        )


def test_views_only_show_own_tenant(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        for view in ("v_price_history", "v_last_customer_price"):
            tenants = (
                conn.execute(text(f"SELECT DISTINCT tenant_id FROM {view}")).scalars().all()  # noqa: S608
            )
            assert tenants == [tenant_a.id]


def test_malformed_tenant_setting_fails_closed(engine: Engine, tenant_a: SeededTenant) -> None:
    with pytest.raises(DBAPIError, match="uuid"), engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL ROLE parttrail_app")
        conn.execute(text("SELECT set_config('app.tenant_id', 'not-a-uuid', true)"))
        conn.execute(text("SELECT count(*) FROM items"))


def test_tenant_setting_does_not_leak_between_transactions(
    engine: Engine, tenant_a: SeededTenant
) -> None:
    with engine.connect() as conn:
        with conn.begin():
            conn.exec_driver_sql("SET LOCAL ROLE parttrail_app")
            conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_a.id)}
            )
        with conn.begin():
            conn.exec_driver_sql("SET LOCAL ROLE parttrail_app")
            assert conn.execute(text("SELECT count(*) FROM items")).scalar_one() == 0


def test_app_cannot_insert_tenants_directly(engine: Engine) -> None:
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        no_tenant_transaction(engine) as conn,
    ):
        conn.execute(text("INSERT INTO tenants (slug, name) VALUES ('sneaky', 'Sneaky')"))


def test_audit_log_cannot_be_changed_by_the_app(engine: Engine, tenant_a: SeededTenant) -> None:
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        tenant_transaction(engine, tenant_a.id) as conn,
    ):
        conn.execute(text("UPDATE audit_log SET action = 'tampered'"))


def test_audit_log_cannot_be_changed_even_by_the_owner(
    engine: Engine, tenant_a: SeededTenant
) -> None:
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_log WHERE tenant_id = :a"), {"a": tenant_a.id})


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT email FROM customers",
        "SELECT qbo_id FROM sales_documents",
        "SELECT memo FROM purchase_documents",
        "SELECT * FROM users",
        "SELECT * FROM ai_settings",
        "SELECT * FROM tenant_keys",
    ],
)
def test_ai_reader_role_cannot_read_private_columns(
    engine: Engine, tenant_a: SeededTenant, sql: str
) -> None:
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        tenant_transaction(engine, tenant_a.id, role="parttrail_ai_reader") as conn,
    ):
        conn.execute(text(sql))


def test_ai_reader_role_sees_one_company(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    with tenant_transaction(engine, tenant_a.id, role="parttrail_ai_reader") as conn:
        ids = conn.execute(text("SELECT id FROM ai.customers")).scalars().all()
    assert tenant_a.customer_id in ids and tenant_b.customer_id not in ids
