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
from sqlalchemy import Engine, create_engine, text  # noqa: E402

from app.db.session import tenant_transaction  # noqa: E402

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
)


def alembic_config() -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["database_url"] = DB_URL
    return cfg


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    if not DB_URL:
        if IN_CI:
            pytest.fail("PARTTRAIL_DATABASE_URL must be set in CI")
        pytest.skip("PARTTRAIL_DATABASE_URL not set")
    cfg = alembic_config()
    # Prove the migration runs both ways, then leave the schema in place for the tests.
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    eng = create_engine(DB_URL)
    yield eng
    eng.dispose()
    command.downgrade(cfg, "base")


@dataclass(frozen=True)
class SeededTenant:
    id: uuid.UUID
    slug: str
    customer_id: uuid.UUID
    vendor_id: uuid.UUID
    item_id: uuid.UUID
    sales_doc_id: uuid.UUID
    purchase_doc_id: uuid.UUID


def seed_realm_hash(slug: str) -> bytes:
    """Stands in for the keyed realm fingerprint of a seeded company."""
    return hashlib.sha256(f"realm-{slug}".encode()).digest()


def create_tenant(engine: Engine, name: str) -> tuple[uuid.UUID, str]:
    slug = f"{name.lower().replace(' ', '-')}-{uuid.uuid4().hex[:8]}"
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL ROLE parttrail_app")
        tid = conn.execute(
            text("SELECT create_tenant(:s, :n)"), {"s": slug, "n": name}
        ).scalar_one()
    return tid, slug


def seed_tenant(engine: Engine, name: str) -> SeededTenant:
    """One row in every tenant table, written through the app role like the real app."""
    tid, slug = create_tenant(engine, name)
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
    return SeededTenant(tid, slug, customer, vendor, item, sales_doc, purchase_doc)


@pytest.fixture(scope="session")
def tenant_a(engine: Engine) -> SeededTenant:
    return seed_tenant(engine, "Acme Trucks")


@pytest.fixture(scope="session")
def tenant_b(engine: Engine) -> SeededTenant:
    return seed_tenant(engine, "Bolt Parts")


# API fixtures shared by every test module in this folder.
from .ai_fakes import models, spans  # noqa: E402, F401
from .helpers import app, company, settings  # noqa: E402, F401
