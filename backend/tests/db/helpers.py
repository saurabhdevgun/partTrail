"""Shared helpers for API tests that run against the real database."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.cli import provision_tenant
from app.core import totp
from app.core.config import Settings
from app.main import create_app

DB_URL = os.environ.get("PARTTRAIL_DATABASE_URL", "")

PASSWORD = "brake chambers on aisle 4"
SESSION_COOKIE = "__Host-pt_session"


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(
        environment="test",
        database_url=DB_URL,
        qbo_client_id="test-client",
        qbo_client_secret="test-secret",
    )


@pytest.fixture(scope="session")
def app(engine: Engine, settings: Settings) -> FastAPI:
    application = create_app(settings)
    application.state.engine.dispose()
    application.state.engine = engine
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


@pytest.fixture
def company(app: FastAPI, engine: Engine, settings: Settings) -> Iterator[Company]:
    slug = f"co-{uuid.uuid4().hex[:10]}"
    owner = f"owner@{slug}.example.com"
    made = provision_tenant(engine, settings, slug, "Test Co", "CA", owner)
    client = client_for(app, slug)
    r = client.post(
        "/api/auth/accept-invite",
        json={"token": made.invite_token, "full_name": "Olive Owner", "password": PASSWORD},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "ok", "must_set_up_2fa": True}
    yield Company(slug, made.tenant_id, client, owner)
    client.close()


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
