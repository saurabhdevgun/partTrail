"""Shared helpers for API tests that run against the real database."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, pool, text

from app import provisioning
from app.companies import Company as CompanyRecord
from app.companies import CompanyDatabases, Directory, admin_url
from app.core import totp
from app.core.config import Settings
from app.main import create_app

DB_URL = os.environ.get("PARTTRAIL_DATABASE_URL", "")
# Every test company's database is copied from this one (see conftest.engine).
TEMPLATE = "parttrail_test_template"

PASSWORD = "brake chambers on aisle 4"
SESSION_COOKIE = "__Host-pt_session"


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(
        environment="test",
        database_url=DB_URL,
        company_template_db=TEMPLATE,
        qbo_client_id="test-client",
        qbo_client_secret="test-secret",
        client_ip_header="cf-connecting-ip",  # as if behind an edge that sets it
    )


@pytest.fixture(scope="session")
def app(
    engine: Engine, settings: Settings, databases: CompanyDatabases, directory: Directory
) -> FastAPI:
    application = create_app(settings)
    application.state.databases = databases
    application.state.directory = directory
    return application


def client_for(app: FastAPI, slug: str) -> TestClient:
    return TestClient(app, base_url=f"https://{slug}.parttrail.app")


def csrf(response: httpx.Response) -> dict[str, str]:
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def code(secret: str, steps_ahead: int = 0) -> str:
    return totp.code_at_step(secret, totp.time_step() + steps_ahead)


def wrong(secret: str) -> str:
    right = code(secret)
    return right[:-1] + str((int(right[-1]) + 5) % 10)


@dataclass
class Company:
    slug: str
    tenant_id: uuid.UUID
    client: TestClient
    owner_email: str
    record: CompanyRecord
    engine: Engine  # the company's own login on its own database, as the app uses it
    admin: Engine  # the admin login on the same database, for checks the app can't make


def make_company(
    app: FastAPI, settings: Settings, databases: CompanyDatabases, name: str = "Test Co"
) -> tuple[Company, str]:
    """A new company with its own database, and its owner's one-time invite token."""
    slug = f"co-{uuid.uuid4().hex[:10]}"
    owner = f"owner@{slug}.example.com"
    made = provisioning.create_company(settings, slug, name, "CA", owner)
    admin = create_engine(admin_url(settings, made.company.db_name), poolclass=pool.NullPool)
    found = Company(
        slug,
        made.company.id,
        client_for(app, slug),
        owner,
        made.company,
        databases.engine(made.company),
        admin,
    )
    return found, made.invite_token


def drop_company(
    settings: Settings, databases: CompanyDatabases, platform: Engine, found: Company
) -> None:
    found.client.close()
    databases.forget(found.record)
    with platform.begin() as conn:
        conn.execute(text("DELETE FROM companies WHERE id = :i"), {"i": found.tenant_id})
    provisioning.drop_database(settings, found.record.db_name)


@pytest.fixture
def extra_companies(
    app: FastAPI, engine: Engine, settings: Settings, databases: CompanyDatabases
) -> Iterator[Callable[[str], tuple[Company, str]]]:
    """Make more companies in a test: returns (company, owner's invite token). Removed after."""
    made: list[Company] = []

    def make(name: str) -> tuple[Company, str]:
        found, token = make_company(app, settings, databases, name)
        made.append(found)
        return found, token

    yield make
    for found in made:
        drop_company(settings, databases, engine, found)


@pytest.fixture
def company(
    app: FastAPI, engine: Engine, settings: Settings, databases: CompanyDatabases
) -> Iterator[Company]:
    made, token = make_company(app, settings, databases)
    client = made.client
    r = client.post(
        "/api/auth/accept-invite",
        json={"token": token, "full_name": "Olive Owner", "password": PASSWORD},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "ok", "must_set_up_2fa": True}
    yield made
    drop_company(settings, databases, engine, made)


@dataclass
class SignedIn:
    client: TestClient
    headers: dict[str, str]
    secret: str


def owner_with_2fa(company: Company) -> SignedIn:
    c = company.client
    r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
    assert r.json()["status"] == "mfa_setup_required"
    setup = c.post("/api/auth/2fa/setup", headers=csrf(r))
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = c.post("/api/auth/2fa/enable", json={"code": code(secret)}, headers=csrf(r))
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["status"] == "ok"
    return SignedIn(c, csrf(enabled), secret)


def invite_and_join(
    app: FastAPI, inviter: SignedIn, slug: str, email: str, role: str
) -> TestClient:
    r = inviter.client.post(
        "/api/users/invites", json={"email": email, "role": role}, headers=inviter.headers
    )
    assert r.status_code == 201, r.text
    token = r.json()["invite_url"].split("#token=", 1)[1]
    fresh = client_for(app, slug)
    joined = fresh.post(
        "/api/auth/accept-invite",
        json={"token": token, "full_name": f"{role.title()} Person", "password": PASSWORD},
    )
    assert joined.status_code == 200, joined.text
    return fresh


def login_ok(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    return csrf(r)
