"""Fixtures for tests that need a real Postgres.

Locally these tests skip when the database libraries or PARTTRAIL_DATABASE_URL are missing.
In CI (CI=true) a missing dependency or database fails the run instead of skipping it.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

IN_CI = bool(os.environ.get("CI"))
if not IN_CI:
    for module in ("sqlalchemy", "psycopg", "alembic", "fastapi"):
        pytest.importorskip(module, reason=f"{module} not installed")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import Engine, create_engine, make_url, pool, text  # noqa: E402

from app import provisioning  # noqa: E402
from app.ai.embeddings import MiniLM  # noqa: E402
from app.ai.question_filter import QuestionFilter, load_examples  # noqa: E402
from app.companies import Company, CompanyDatabases, Directory, admin_url  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.db.session import tenant_transaction  # noqa: E402

from .helpers import TEMPLATE  # noqa: E402

BACKEND = Path(__file__).resolve().parents[2]
DB_URL = os.environ.get("PARTTRAIL_DATABASE_URL", "")

# Tables that hold tenant data. test_schema checks this list against the live database.
TENANT_TABLES = (
    "users",
    "qbo_connections",
    "sync_state",
    "customers",
    "vendors",
    "items",
    "sales_documents",
    "sales_lines",
    "purchase_documents",
    "purchase_lines",
    "payments",
    "audit_log",
    "sessions",
    "invites",
    "tenant_keys",
    "audit_anchors",
    "oauth_states",
    "ai_settings",
    "ai_usage",
    "documents",
    "accounts",
    "tax_codes",
    "recovery_codes",
)


def alembic_config(url: str, section: str = "alembic") -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"), ini_section=section)
    cfg.attributes["database_url"] = url
    return cfg


def is_test_database(url: str) -> bool:
    """These tests drop every company in the directory and reset the platform database, so
    they only run against a database named for tests (CI's parttrail_test; `make test`)."""
    return (make_url(url).database or "").endswith("_test")


def _drop_registered(settings: Settings, platform: Engine) -> None:
    """Drop the company databases a previous (interrupted) run left behind, by name from the
    directory, so a developer's own companies on the same server are never touched."""
    with platform.connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('public.companies') IS NOT NULL")).scalar()
        names = (
            conn.execute(text("SELECT db_name FROM companies")).scalars().all() if exists else []
        )
    for name in names:
        provisioning.drop_database(settings, name)


@pytest.fixture(scope="session")
def engine(settings: Settings) -> Iterator[Engine]:
    """The platform database, as the admin. Company databases come from the template."""
    if not DB_URL:
        if IN_CI:
            pytest.fail("PARTTRAIL_DATABASE_URL must be set in CI")
        pytest.skip("PARTTRAIL_DATABASE_URL not set")
    if not is_test_database(DB_URL):
        pytest.exit(
            "Refusing to run: these tests delete every company in the database at "
            "PARTTRAIL_DATABASE_URL. Point it at a database whose name ends in _test, "
            "or run `make test`, which does.",
            returncode=2,
        )
    platform = create_engine(DB_URL, poolclass=pool.NullPool)
    _drop_registered(settings, platform)
    provisioning.drop_database(settings, TEMPLATE)
    # Prove both chains of migrations run both ways, then leave the latest schema in place.
    platform_cfg = alembic_config(DB_URL, "platform")
    for step in (command.downgrade, command.upgrade, command.downgrade, command.upgrade):
        step(platform_cfg, "base" if step is command.downgrade else "head")
    provisioning.ensure_template(settings)
    template_cfg = alembic_config(admin_url(settings, TEMPLATE).render_as_string(False))
    for step in (command.downgrade, command.upgrade):
        step(template_cfg, "base" if step is command.downgrade else "head")
    yield platform
    _drop_registered(settings, platform)
    with platform.begin() as conn:
        conn.execute(text("DELETE FROM companies"))
    provisioning.drop_database(settings, TEMPLATE)
    command.downgrade(platform_cfg, "base")
    platform.dispose()


@pytest.fixture(scope="session")
def databases(settings: Settings, engine: Engine) -> Iterator[CompanyDatabases]:
    found = CompanyDatabases(settings, pool_size=1, max_overflow=3)
    yield found
    found.dispose_all()


@pytest.fixture(scope="session")
def directory(engine: Engine) -> Directory:
    return Directory(engine, ttl=0)  # no caching: tests change companies and look again


def admin_engine(settings: Settings, record: Company) -> Engine:
    """The admin login on one company's database: for checks the app itself may not make."""
    return create_engine(admin_url(settings, record.db_name), poolclass=pool.NullPool)


@dataclass(frozen=True)
class SeededTenant:
    id: uuid.UUID
    slug: str
    engine: Engine  # the company's own login on its own database
    admin: Engine  # the admin login on the same database
    db_name: str
    customer_id: uuid.UUID
    vendor_id: uuid.UUID
    item_id: uuid.UUID
    sales_doc_id: uuid.UUID
    purchase_doc_id: uuid.UUID

    @property
    def record(self) -> Company:
        return Company(self.id, self.slug, "", self.db_name, None, "active", frozenset())


def seed_realm_hash(slug: str) -> bytes:
    """Stands in for the keyed realm fingerprint of a seeded company."""
    return hashlib.sha256(f"realm-{slug}".encode()).digest()


def new_company(
    settings: Settings, databases: CompanyDatabases, name: str
) -> tuple[provisioning.NewCompany, Engine, Engine]:
    slug = f"{name.lower().replace(' ', '-')}-{uuid.uuid4().hex[:8]}"
    made = provisioning.create_company(settings, slug, name, "CA", f"owner@{slug}.example.com")
    return made, databases.engine(made.company), admin_engine(settings, made.company)


def seed_tenant(settings: Settings, databases: CompanyDatabases, name: str) -> SeededTenant:
    """A company with one row in every tenant table, written through its own login."""
    made, engine, admin = new_company(settings, databases, name)
    return seed_rows(engine, admin, made.company.id, made.company.slug, name)


def seed_rows(engine: Engine, admin: Engine, tid: uuid.UUID, slug: str, name: str) -> SeededTenant:
    """One row in every tenant table for tenant `tid`, through the app role."""
    with tenant_transaction(engine, tid) as conn:

        def insert(sql: str, **params: object) -> uuid.UUID:
            return conn.execute(text(sql), {"t": tid, **params}).scalar_one()  # type: ignore[no-any-return]

        user = insert(
            "INSERT INTO users (tenant_id, email, role) VALUES (:t, :e, 'owner') RETURNING id",
            e=f"owner@{slug}.example.com",
        )
        conn.execute(
            text(
                "INSERT INTO qbo_connections (tenant_id, realm_id_enc, realm_hash, environment) "
                "VALUES (:t, :enc, :h, 'sandbox')"
            ),
            {"t": tid, "enc": os.urandom(40), "h": seed_realm_hash(slug)},
        )
        conn.execute(
            text("INSERT INTO sync_state (tenant_id, entity) VALUES (:t, 'Invoice')"), {"t": tid}
        )
        customer = insert(
            "INSERT INTO customers (tenant_id, display_name) VALUES (:t, :n) RETURNING id",
            n=f"{name} customer",
        )
        vendor = insert(
            "INSERT INTO vendors (tenant_id, display_name) VALUES (:t, :n) RETURNING id",
            n=f"{name} vendor",
        )
        item = insert(
            "INSERT INTO items (tenant_id, name, sku, unit_price) "
            "VALUES (:t, :n, :sku, 100) RETURNING id",
            n=f"{name} part",
            sku=f"{name[:3].upper()}-100",
        )
        sales_doc = insert(
            "INSERT INTO sales_documents (tenant_id, doc_type, customer_id, txn_date, total) "
            "VALUES (:t, 'invoice', :c, '2026-11-01', 90) RETURNING id",
            c=customer,
        )
        conn.execute(
            text(
                "INSERT INTO sales_lines (tenant_id, document_id, item_id, qty, unit_price, amount)"
                " VALUES (:t, :d, :i, 1, 90, 90)"
            ),
            {"t": tid, "d": sales_doc, "i": item},
        )
        purchase_doc = insert(
            "INSERT INTO purchase_documents (tenant_id, doc_type, vendor_id, txn_date, total) "
            "VALUES (:t, 'bill', :v, '2026-11-02', 40) RETURNING id",
            v=vendor,
        )
        conn.execute(
            text(
                "INSERT INTO purchase_lines (tenant_id, document_id, item_id, qty, amount) "
                "VALUES (:t, :d, :i, 1, 40)"
            ),
            {"t": tid, "d": purchase_doc, "i": item},
        )
        conn.execute(
            text(
                "INSERT INTO payments (tenant_id, payment_type, customer_id, txn_date, total) "
                "VALUES (:t, 'customer_payment', :c, '2026-11-03', 90)"
            ),
            {"t": tid, "c": customer},
        )
        conn.execute(
            text("INSERT INTO ai_settings (tenant_id, model) VALUES (:t, 'claude-sonnet-5-5')"),
            {"t": tid},
        )
        conn.execute(
            text(
                "INSERT INTO ai_usage (tenant_id, purpose, provider, model, key_source, "
                "input_tokens, output_tokens, cost_usd, duration_ms, ok) "
                "VALUES (:t, 'seed', 'anthropic', 'claude-sonnet-5-5', 'platform', "
                "1, 1, 0, 1, true)"
            ),
            {"t": tid},
        )
        conn.execute(
            text(
                "INSERT INTO sessions (id_hash, tenant_id, user_id, csrf_hash, mfa_state, "
                "expires_at) VALUES (:h, :t, :u, :c, 'complete', now() + interval '1 hour')"
            ),
            {"h": os.urandom(32), "t": tid, "u": user, "c": os.urandom(32)},
        )
        conn.execute(
            text("INSERT INTO recovery_codes (code_hash, tenant_id, user_id) VALUES (:h, :t, :u)"),
            {"h": os.urandom(32), "t": tid, "u": user},
        )
        conn.execute(
            text(
                "INSERT INTO invites (token_hash, tenant_id, email, role, expires_at) "
                "VALUES (:h, :t, :e, 'viewer', now() + interval '1 day')"
            ),
            {"h": os.urandom(32), "t": tid, "e": f"invitee@{slug}.example.com"},
        )
        conn.execute(
            text(
                "INSERT INTO audit_log (tenant_id, actor_user_id, action) VALUES (:t, :u, 'seed')"
            ),
            {"t": tid, "u": user},
        )
        conn.execute(
            text(
                "INSERT INTO oauth_states (state_hash, tenant_id, user_id, provider, expires_at) "
                "VALUES (:h, :t, :u, 'quickbooks', now() + interval '10 minutes')"
            ),
            {"h": os.urandom(32), "t": tid, "u": user},
        )
        conn.execute(
            text("INSERT INTO accounts (tenant_id, name) VALUES (:t, :n)"),
            {"t": tid, "n": f"{name} account"},
        )
        conn.execute(
            text("INSERT INTO tax_codes (tenant_id, name) VALUES (:t, 'HST ON')"), {"t": tid}
        )
        conn.execute(
            text(
                "INSERT INTO documents (tenant_id, uploaded_by, file_type, size_bytes, sha256, "
                "filename_enc, content_enc) VALUES (:t, :u, 'csv', 3, :h, :f, :c)"
            ),
            {"t": tid, "u": user, "h": os.urandom(32), "f": os.urandom(40), "c": os.urandom(40)},
        )
        conn.execute(
            text("INSERT INTO tenant_keys (tenant_id, version, wrapped_key) VALUES (:t, 1, :w)"),
            {"t": tid, "w": os.urandom(64)},
        )
        conn.execute(
            text(
                "INSERT INTO audit_anchors (tenant_id, seq, hash, key_id, sig_ml_dsa, sig_ed25519)"
                " VALUES (:t, 1, :h, 'seed', :m, :e)"
            ),
            {"t": tid, "h": os.urandom(32), "m": os.urandom(16), "e": os.urandom(16)},
        )
    with engine.connect() as conn:
        db_name = conn.execute(text("SELECT current_database()")).scalar_one()
    return SeededTenant(
        tid, slug, engine, admin, db_name, customer, vendor, item, sales_doc, purchase_doc
    )


@pytest.fixture(scope="session")
def tenant_a(settings: Settings, databases: CompanyDatabases) -> SeededTenant:
    return seed_tenant(settings, databases, "Acme Trucks")


@pytest.fixture(scope="session")
def tenant_b(settings: Settings, databases: CompanyDatabases) -> SeededTenant:
    return seed_tenant(settings, databases, "Bolt Parts")


MODEL_DIR = os.environ.get("PARTTRAIL_EMBEDDING_MODEL_DIR", "")


@pytest.fixture(scope="session")
def minilm() -> MiniLM:
    """The real local embedding model. CI downloads it; locally, run download-model first."""
    if not MODEL_DIR:
        if IN_CI:
            pytest.fail("PARTTRAIL_EMBEDDING_MODEL_DIR must be set in CI")
        pytest.skip("PARTTRAIL_EMBEDDING_MODEL_DIR not set")
    return MiniLM(Path(MODEL_DIR))


@pytest.fixture(scope="session")
def question_filter(engine: Engine, minilm: MiniLM) -> QuestionFilter:
    load_examples(engine, minilm)
    return QuestionFilter(engine, minilm)


# API fixtures shared by every test module in this folder.
from .ai_fakes import models, spans  # noqa: E402, F401
from .helpers import app, company, extra_companies, settings  # noqa: E402, F401
