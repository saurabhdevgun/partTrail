"""Schema rules: RLS everywhere, sensible constraints, part-number search and price history."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app import provisioning
from app.companies import Company, CompanyDatabases, Directory
from app.core.config import Settings
from app.db.session import no_tenant_transaction, tenant_transaction

from .conftest import TENANT_TABLES, SeededTenant, alembic_config, seed_realm_hash

pytestmark = pytest.mark.db


def test_databases_are_at_latest_migration(engine: Engine, tenant_a: SeededTenant) -> None:
    def head(section: str) -> str | None:
        return ScriptDirectory.from_config(alembic_config("", section)).get_current_head()

    with tenant_a.admin.connect() as conn:
        company = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    with engine.connect() as conn:
        platform = conn.execute(
            text("SELECT version_num FROM alembic_platform_version")
        ).scalar_one()
    assert company == head("alembic")
    assert platform == head("platform")


def test_every_table_with_tenant_id_has_row_level_security(tenant_a: SeededTenant) -> None:
    with tenant_a.admin.connect() as conn:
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


def test_app_roles_are_not_superusers_and_own_nothing(tenant_a: SeededTenant) -> None:
    with tenant_a.admin.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole "
                "FROM pg_roles WHERE rolname IN ('parttrail_app', 'parttrail_ai_reader', "
                "'parttrail_platform') OR rolname LIKE 'ptc\\_%'"
            )
        ).all()
        owned = conn.execute(
            text(
                "SELECT count(*) FROM pg_tables WHERE tableowner IN "
                "('parttrail_app', 'parttrail_ai_reader') OR tableowner LIKE 'ptc\\_%'"
            )
        ).scalar_one()
    assert len(rows) >= 4
    assert [r.rolname for r in rows if r.rolsuper or r.rolbypassrls] == []
    assert [r.rolname for r in rows if r.rolcreatedb or r.rolcreaterole] == []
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
def test_part_numbers_are_normalised(tenant_a: SeededTenant, sku: str, expected: str) -> None:
    with tenant_transaction(tenant_a.engine, tenant_a.id) as conn:
        norm = conn.execute(
            text(
                "INSERT INTO items (tenant_id, name, sku) VALUES (:t, 'Norm test', :s) "
                "RETURNING part_number_norm"
            ),
            {"t": tenant_a.id, "s": sku},
        ).scalar_one()
        conn.rollback()
    assert norm == expected


def test_item_name_is_used_when_there_is_no_sku(tenant_a: SeededTenant) -> None:
    with tenant_transaction(tenant_a.engine, tenant_a.id) as conn:
        part, norm = conn.execute(
            text(
                "INSERT INTO items (tenant_id, name, sku) VALUES (:t, 'Air dryer AD-9', '  ') "
                "RETURNING part_number, part_number_norm"
            ),
            {"t": tenant_a.id},
        ).one()
        conn.rollback()
    assert (part, norm) == ("Air dryer AD-9", "AIRDRYERAD9")


def test_fuzzy_part_search_finds_near_matches(tenant_a: SeededTenant) -> None:
    with tenant_transaction(tenant_a.engine, tenant_a.id) as conn:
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


def test_last_customer_price_is_the_most_recent_sale(tenant_a: SeededTenant) -> None:
    with tenant_transaction(tenant_a.engine, tenant_a.id) as conn:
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


def test_credit_memos_are_not_price_history(tenant_a: SeededTenant) -> None:
    with tenant_transaction(tenant_a.engine, tenant_a.id) as conn:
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


def test_same_quickbooks_id_allowed_across_document_types(tenant_a: SeededTenant) -> None:
    # QuickBooks numbers invoices and sales receipts separately, so both can be Id 7.
    with tenant_transaction(tenant_a.engine, tenant_a.id) as conn:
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


def test_payment_direction_must_match_party(tenant_a: SeededTenant) -> None:
    with (
        pytest.raises(DBAPIError, match="check constraint"),
        tenant_transaction(tenant_a.engine, tenant_a.id) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO payments (tenant_id, payment_type, vendor_id, txn_date) "
                "VALUES (:t, 'customer_payment', :v, '2026-12-01')"
            ),
            {"t": tenant_a.id, "v": tenant_a.vendor_id},
        )


def test_updated_at_changes_on_update(tenant_a: SeededTenant) -> None:
    with tenant_transaction(tenant_a.engine, tenant_a.id) as conn:
        before = conn.execute(
            text("SELECT updated_at FROM customers WHERE id = :c"), {"c": tenant_a.customer_id}
        ).scalar_one()
        conn.execute(text("SELECT pg_sleep(0.01)"))
        # now() is fixed per transaction, so update in a new transaction below.
    with tenant_transaction(tenant_a.engine, tenant_a.id) as conn:
        after = conn.execute(
            text("UPDATE customers SET phone = '555-0100' WHERE id = :c RETURNING updated_at"),
            {"c": tenant_a.customer_id},
        ).scalar_one()
    assert after > before


class TestCreatingCompanies:
    def test_slug_is_lowercased_and_currency_follows_country(
        self, engine: Engine, settings: Settings, databases: CompanyDatabases
    ) -> None:
        slug = f"Maple-{uuid.uuid4().hex[:6]}"
        made = provisioning.create_company(settings, slug, " Maple Parts ", "US", "o@maple.test")
        try:
            assert made.company.slug == slug.lower()
            assert made.company.name == "Maple Parts"
            with tenant_transaction(databases.engine(made.company), made.company.id) as conn:
                row = conn.execute(text("SELECT slug, name, home_currency FROM tenants")).one()
            assert row == (slug.lower(), "Maple Parts", "USD")
        finally:
            _remove(settings, databases, engine, made.company)

    @pytest.mark.parametrize(
        "slug", ["admin", "www", "API", "a", "-acme", "acme-", "acme_trucks", "acme trucks", "a.b"]
    )
    def test_bad_slugs_are_refused(self, settings: Settings, slug: str) -> None:
        with pytest.raises(provisioning.ProvisioningError, match="can't be used"):
            provisioning.create_company(settings, slug, "x", "CA", "o@x.test")

    def test_duplicate_slug_is_refused(self, settings: Settings, tenant_a: SeededTenant) -> None:
        with pytest.raises(provisioning.ProvisioningError, match="already in use"):
            provisioning.create_company(settings, tenant_a.slug.upper(), "Copy", "CA", "o@x.test")

    def test_reserved_slugs_are_refused_inside_the_database_too(
        self, tenant_a: SeededTenant
    ) -> None:
        with (
            pytest.raises(DBAPIError, match="reserved"),
            no_tenant_transaction(tenant_a.engine) as conn,
        ):
            conn.execute(text("SELECT create_tenant('admin', 'x')"))

    def test_a_failed_set_up_leaves_nothing_behind(
        self, engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        made: list[str] = []
        create = provisioning._create_database

        def record(settings: Settings, db_name: str) -> None:
            made.append(db_name)
            create(settings, db_name)

        def broken(*_: object) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr(provisioning, "_create_database", record)
        monkeypatch.setattr(provisioning, "_set_up_company", broken)
        slug = f"broken-{uuid.uuid4().hex[:6]}"
        with pytest.raises(RuntimeError):
            provisioning.create_company(settings, slug, "Broken", "CA", "o@x.test")
        assert len(made) == 1
        assert not provisioning.database_exists(settings, made[0])
        with engine.connect() as conn:
            count = conn.execute(
                text("SELECT count(*) FROM companies WHERE slug = :s"), {"s": slug}
            ).scalar_one()
            login = conn.execute(
                text("SELECT count(*) FROM pg_roles WHERE rolname = :n"), {"n": made[0]}
            ).scalar_one()
        assert (count, login) == (0, 0)

    def test_a_failed_database_creation_leaves_no_login_behind(
        self, engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(provisioning.secrets, "token_hex", lambda _n: "00000000deadbeef")
        broken = settings.model_copy(update={"company_template_db": "no_such_template"})
        with pytest.raises(DBAPIError, match="no_such_template"):
            provisioning.create_company(broken, f"nt-{uuid.uuid4().hex[:6]}", "X", "CA", "o@x.t")
        with engine.connect() as conn:
            left = conn.execute(
                text("SELECT count(*) FROM pg_roles WHERE rolname = 'ptc_00000000deadbeef'")
            ).scalar_one()
        assert left == 0
        assert not provisioning.database_exists(settings, "ptc_00000000deadbeef")


def _remove(
    settings: Settings, databases: CompanyDatabases, platform: Engine, company: Company
) -> None:
    databases.forget(company)
    with platform.begin() as conn:
        conn.execute(text("DELETE FROM companies WHERE id = :i"), {"i": company.id})
    provisioning.drop_database(settings, company.db_name)


class TestDirectory:
    def test_slug_lookup_is_case_insensitive(
        self, directory: Directory, tenant_a: SeededTenant
    ) -> None:
        found = directory.by_slug(tenant_a.slug.upper())
        assert found is not None and found.id == tenant_a.id
        assert found.db_name.startswith("ptc_")

    def test_unknown_slug_returns_nothing(self, directory: Directory) -> None:
        assert directory.by_slug("no-such-company") is None

    def test_suspended_company_cannot_be_found(
        self, engine: Engine, directory: Directory, tenant_b: SeededTenant
    ) -> None:
        with engine.begin() as conn:  # admin: suspending is an operator action
            conn.execute(
                text("UPDATE companies SET status = 'suspended' WHERE id = :i"), {"i": tenant_b.id}
            )
        try:
            assert directory.by_slug(tenant_b.slug) is None
            assert tenant_b.slug not in [c.slug for c in directory.companies()]
            assert tenant_b.slug in [c.slug for c in directory.companies(include_suspended=True)]
            assert directory.get(tenant_b.id) is not None
        finally:
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE companies SET status = 'active' WHERE id = :i"), {"i": tenant_b.id}
                )

    def test_a_quickbooks_company_links_to_one_company_only(
        self, directory: Directory, tenant_a: SeededTenant, tenant_b: SeededTenant
    ) -> None:
        realm = seed_realm_hash(f"directory-{uuid.uuid4().hex}")
        assert directory.company_for_realm(realm) is None
        assert directory.claim_realm(tenant_a.id, realm) is True
        assert directory.claim_realm(tenant_a.id, realm) is True  # again: still ours
        assert directory.claim_realm(tenant_b.id, realm) is False
        found = directory.company_for_realm(realm)
        assert found is not None and found.id == tenant_a.id
        directory.release_realm(tenant_a.id)
        assert directory.company_for_realm(realm) is None

    def test_the_cache_cannot_grow_without_limit(
        self, engine: Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import companies

        monkeypatch.setattr(companies, "CACHE_LIMIT", 2)
        cached = Directory(engine)
        for slug in ("nope-1", "nope-2", "nope-3"):
            assert cached.by_slug(slug) is None
        assert list(cached._cache) == ["nope-3"]

    def test_lookups_are_cached_briefly(self, engine: Engine, tenant_a: SeededTenant) -> None:
        now = [0.0]
        cached = Directory(engine, ttl=30, clock=lambda: now[0])
        first = cached.by_slug(tenant_a.slug)
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE companies SET name = 'Renamed' WHERE id = :i"), {"i": tenant_a.id}
            )
        try:
            assert cached.by_slug(tenant_a.slug) == first
            now[0] = 31.0
            renamed = cached.by_slug(tenant_a.slug)
            assert renamed is not None and renamed.name == "Renamed"
            cached.forget()
        finally:
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE companies SET name = 'Acme Trucks' WHERE id = :i"),
                    {"i": tenant_a.id},
                )


def test_ai_views_apply_row_security_and_are_all_listed(tenant_a: SeededTenant) -> None:
    from app.ai.datasets import ALL_VIEWS

    with tenant_a.admin.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname, coalesce('security_invoker=true' = ANY (c.reloptions), false) "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'ai'"
            )
        ).all()
    assert {name for name, _ in rows} == ALL_VIEWS
    assert [name for name, invoker in rows if not invoker] == []
