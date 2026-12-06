"""Schema rules: RLS everywhere, sensible constraints, part-number search and price history."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app.db.session import no_tenant_transaction, tenant_transaction

from .conftest import (
    TENANT_TABLES,
    SeededTenant,
    alembic_config,
    create_tenant,
    seed_realm_hash,
)

pytestmark = pytest.mark.db


def test_database_is_at_latest_migration(engine: Engine) -> None:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    with engine.connect() as conn:
        current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert current == head


def test_every_table_with_tenant_id_has_row_level_security(engine: Engine) -> None:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity,
                       EXISTS (SELECT 1 FROM pg_policies p
                               WHERE p.tablename = c.relname AND p.schemaname = 'public')
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN information_schema.columns col
                  ON col.table_schema = 'public' AND col.table_name = c.relname
                 AND col.column_name = 'tenant_id'
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                """
            )
        ).all()
    found = {name for name, _, _ in rows}
    assert found == set(TENANT_TABLES), "a new tenant table must be added to TENANT_TABLES"
    missing = [name for name, rls, has_policy in rows if not (rls and has_policy)]
    assert missing == []


def test_app_role_is_not_superuser_and_owns_nothing(engine: Engine) -> None:
    with engine.connect() as conn:
        is_super, bypass = conn.execute(
            text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'parttrail_app'")
        ).one()
        owned = conn.execute(
            text("SELECT count(*) FROM pg_tables WHERE tableowner = 'parttrail_app'")
        ).scalar_one()
    assert not is_super
    assert not bypass
    assert owned == 0


@pytest.mark.parametrize(
    ("sku", "expected"),
    [
        ("abc-12 34", "ABC1234"),
        ("ABC1234", "ABC1234"),
        ("  4321-b ", "4321B"),
        ("K.04/Z", "K04Z"),
    ],
)
def test_part_numbers_are_normalised(
    engine: Engine, tenant_a: SeededTenant, sku: str, expected: str
) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        norm = conn.execute(
            text(
                "INSERT INTO items (tenant_id, name, sku) VALUES (:t, 'Norm test', :s) "
                "RETURNING part_number_norm"
            ),
            {"t": tenant_a.id, "s": sku},
        ).scalar_one()
        conn.rollback()
    assert norm == expected


def test_item_name_is_used_when_there_is_no_sku(engine: Engine, tenant_a: SeededTenant) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        part, norm = conn.execute(
            text(
                "INSERT INTO items (tenant_id, name, sku) VALUES (:t, 'Air dryer AD-9', '  ') "
                "RETURNING part_number, part_number_norm"
            ),
            {"t": tenant_a.id},
        ).one()
        conn.rollback()
    assert (part, norm) == ("Air dryer AD-9", "AIRDRYERAD9")


def test_fuzzy_part_search_finds_near_matches(engine: Engine, tenant_a: SeededTenant) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        conn.execute(
            text(
                "INSERT INTO items (tenant_id, name, sku) VALUES (:t, 'Brake chamber', 'BC-3030')"
            ),
            {"t": tenant_a.id},
        )
        hits = (
            conn.execute(
                text(
                    "SELECT part_number FROM items "
                    "WHERE part_number_norm % :q ORDER BY similarity(part_number_norm, :q) DESC"
                ),
                {"q": "BC303"},
            )
            .scalars()
            .all()
        )
        conn.rollback()
    assert hits[0] == "BC-3030"


def test_last_customer_price_is_the_most_recent_sale(
    engine: Engine, tenant_a: SeededTenant
) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        doc = conn.execute(
            text(
                "INSERT INTO sales_documents (tenant_id, doc_type, customer_id, txn_date, "
                "doc_number) VALUES (:t, 'invoice', :c, '2026-12-01', 'INV-2') RETURNING id"
            ),
            {"t": tenant_a.id, "c": tenant_a.customer_id},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO sales_lines (tenant_id, document_id, item_id, qty, unit_price, amount)"
                " VALUES (:t, :d, :i, 2, 85, 170)"
            ),
            {"t": tenant_a.id, "d": doc, "i": tenant_a.item_id},
        )
        last = conn.execute(
            text(
                "SELECT last_price, list_price, diff_from_list_pct, doc_number "
                "FROM v_last_customer_price WHERE customer_id = :c AND item_id = :i"
            ),
            {"c": tenant_a.customer_id, "i": tenant_a.item_id},
        ).one()
        history = conn.execute(
            text("SELECT count(*) FROM v_price_history WHERE item_id = :i"),
            {"i": tenant_a.item_id},
        ).scalar_one()
        conn.rollback()
    assert last.last_price == Decimal("85")
    assert last.list_price == Decimal("100")
    assert last.diff_from_list_pct == Decimal("-15.00")
    assert last.doc_number == "INV-2"
    assert history == 2


def test_credit_memos_are_not_price_history(engine: Engine, tenant_a: SeededTenant) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        doc = conn.execute(
            text(
                "INSERT INTO sales_documents (tenant_id, doc_type, customer_id, txn_date) "
                "VALUES (:t, 'credit_memo', :c, '2026-12-03') RETURNING id"
            ),
            {"t": tenant_a.id, "c": tenant_a.customer_id},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO sales_lines (tenant_id, document_id, item_id, qty, unit_price, amount)"
                " VALUES (:t, :d, :i, 1, 1, 1)"
            ),
            {"t": tenant_a.id, "d": doc, "i": tenant_a.item_id},
        )
        prices = (
            conn.execute(
                text("SELECT unit_price FROM v_price_history WHERE document_id = :d"), {"d": doc}
            )
            .scalars()
            .all()
        )
        conn.rollback()
    assert prices == []


def test_same_quickbooks_id_allowed_across_document_types(
    engine: Engine, tenant_a: SeededTenant
) -> None:
    # QuickBooks numbers invoices and sales receipts separately, so both can be Id 7.
    with tenant_transaction(engine, tenant_a.id) as conn:
        for doc_type in ("invoice", "sales_receipt"):
            conn.execute(
                text(
                    "INSERT INTO sales_documents (tenant_id, doc_type, qbo_id, txn_date) "
                    "VALUES (:t, :dt, '7', '2026-12-01')"
                ),
                {"t": tenant_a.id, "dt": doc_type},
            )
        with pytest.raises(DBAPIError, match="duplicate key"), conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO sales_documents (tenant_id, doc_type, qbo_id, txn_date) "
                    "VALUES (:t, 'invoice', '7', '2026-12-02')"
                ),
                {"t": tenant_a.id},
            )
        conn.rollback()


def test_payment_direction_must_match_party(engine: Engine, tenant_a: SeededTenant) -> None:
    with (
        pytest.raises(DBAPIError, match="check constraint"),
        tenant_transaction(engine, tenant_a.id) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO payments (tenant_id, payment_type, vendor_id, txn_date) "
                "VALUES (:t, 'customer_payment', :v, '2026-12-01')"
            ),
            {"t": tenant_a.id, "v": tenant_a.vendor_id},
        )


def test_updated_at_changes_on_update(engine: Engine, tenant_a: SeededTenant) -> None:
    with tenant_transaction(engine, tenant_a.id) as conn:
        before = conn.execute(
            text("SELECT updated_at FROM customers WHERE id = :c"), {"c": tenant_a.customer_id}
        ).scalar_one()
        conn.execute(text("SELECT pg_sleep(0.01)"))
        # now() is fixed per transaction, so update in a new transaction below.
    with tenant_transaction(engine, tenant_a.id) as conn:
        after = conn.execute(
            text("UPDATE customers SET phone = '555-0100' WHERE id = :c RETURNING updated_at"),
            {"c": tenant_a.customer_id},
        ).scalar_one()
    assert after > before


class TestTenantSignupRules:
    def test_slug_is_lowercased_and_currency_follows_country(self, engine: Engine) -> None:
        slug = f"Maple-{uuid.uuid4().hex[:6]}"
        with no_tenant_transaction(engine) as conn:
            tid = conn.execute(
                text("SELECT create_tenant(:s, ' Maple Parts ', 'CA')"), {"s": slug}
            ).scalar_one()
        with tenant_transaction(engine, tid) as conn:
            row = conn.execute(text("SELECT slug, name, home_currency FROM tenants")).one()
        assert row == (slug.lower(), "Maple Parts", "CAD")

    def test_us_tenant_uses_usd(self, engine: Engine) -> None:
        with no_tenant_transaction(engine) as conn:
            tid = conn.execute(
                text("SELECT create_tenant(:s, 'Lone Star', 'us')"),
                {"s": f"lonestar-{uuid.uuid4().hex[:6]}"},
            ).scalar_one()
        with tenant_transaction(engine, tid) as conn:
            assert conn.execute(text("SELECT home_currency FROM tenants")).scalar_one() == "USD"

    @pytest.mark.parametrize("slug", ["admin", "www", "API"])
    def test_reserved_slugs_are_refused(self, engine: Engine, slug: str) -> None:
        with pytest.raises(DBAPIError, match="reserved"), no_tenant_transaction(engine) as conn:
            conn.execute(text("SELECT create_tenant(:s, 'x')"), {"s": slug})

    @pytest.mark.parametrize("slug", ["a", "-acme", "acme-", "acme_trucks", "acme trucks", "a.b"])
    def test_invalid_slugs_are_refused(self, engine: Engine, slug: str) -> None:
        with (
            pytest.raises(DBAPIError, match="check constraint"),
            no_tenant_transaction(engine) as conn,
        ):
            conn.execute(text("SELECT create_tenant(:s, 'x')"), {"s": slug})

    def test_duplicate_slug_is_refused(self, engine: Engine, tenant_a: SeededTenant) -> None:
        with (
            pytest.raises(DBAPIError, match="duplicate key"),
            no_tenant_transaction(engine) as conn,
        ):
            conn.execute(text("SELECT create_tenant(:s, 'Copy')"), {"s": tenant_a.slug})


class TestPreLoginLookups:
    def test_slug_lookup_is_case_insensitive(self, engine: Engine, tenant_a: SeededTenant) -> None:
        with no_tenant_transaction(engine) as conn:
            found = conn.execute(
                text("SELECT tenant_id_for_slug(:s)"), {"s": tenant_a.slug.upper()}
            ).scalar_one()
        assert found == tenant_a.id

    def test_unknown_slug_returns_nothing(self, engine: Engine) -> None:
        with no_tenant_transaction(engine) as conn:
            assert (
                conn.execute(text("SELECT tenant_id_for_slug('no-such-tenant')")).scalar_one()
                is None
            )

    def test_suspended_tenant_cannot_be_found(self, engine: Engine) -> None:
        tid, slug = create_tenant(engine, "Gone Away")
        with engine.begin() as conn:  # owner connection: suspending is an admin action
            conn.execute(text("UPDATE tenants SET status = 'suspended' WHERE id = :t"), {"t": tid})
        with no_tenant_transaction(engine) as conn:
            assert (
                conn.execute(text("SELECT tenant_id_for_slug(:s)"), {"s": slug}).scalar_one()
                is None
            )

    def test_realm_lookup_finds_the_connected_tenant(
        self, engine: Engine, tenant_a: SeededTenant
    ) -> None:
        with no_tenant_transaction(engine) as conn:
            found = conn.execute(
                text("SELECT tenant_id_for_realm(:r)"), {"r": seed_realm_hash(tenant_a.slug)}
            ).scalar_one()
        assert found == tenant_a.id


def test_ai_views_apply_row_security_and_are_all_listed(engine: Engine) -> None:
    from app.ai.datasets import ALL_VIEWS

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname, coalesce('security_invoker=true' = ANY (c.reloptions), false) "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'ai'"
            )
        ).all()
    assert {name for name, _ in rows} == ALL_VIEWS
    assert [name for name, invoker in rows if not invoker] == []
