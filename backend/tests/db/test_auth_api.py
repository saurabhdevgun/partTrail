"""Sign-in, 2FA, roles and invites, end to end through the HTTP API on a real database."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.cli import main as cli_main
from app.cli import provision_tenant
from app.core import totp
from app.core.config import Settings
from app.main import create_app

from .conftest import DB_URL

pytestmark = pytest.mark.db

PASSWORD = "brake chambers on aisle 4"
SESSION_COOKIE = "__Host-pt_session"


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(environment="test", database_url=DB_URL)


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


# ---------------------------------------------------------------------------------------------
# Owner journey and 2FA
# ---------------------------------------------------------------------------------------------


def test_owner_must_turn_on_2fa_before_doing_anything(company: Company) -> None:
    c = company.client
    r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
    assert r.status_code == 200
    assert r.json()["status"] == "mfa_setup_required"
    me = c.get("/api/auth/me").json()
    assert me["mfa_state"] == "setup_required"
    assert me["permissions"] == []
    assert c.get("/api/users").status_code == 403


def test_owner_full_journey(company: Company) -> None:
    owner = owner_with_2fa(company)
    me = owner.client.get("/api/auth/me").json()
    assert me["role"] == "owner"
    assert me["mfa_state"] == "complete"
    assert me["totp_enabled"] is True
    assert me["tenant_slug"] == company.slug
    assert "manage_users" in me["permissions"]
    users = owner.client.get("/api/users").json()
    assert [u["email"] for u in users] == [company.owner_email]
    assert "password_hash" not in users[0]


def test_second_login_asks_for_code(company: Company) -> None:
    owner = owner_with_2fa(company)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    c = company.client
    r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
    assert r.json()["status"] == "mfa_required"
    assert c.get("/api/users").status_code == 403
    bad = c.post("/api/auth/login/verify", json={"code": wrong(owner.secret)}, headers=csrf(r))
    assert bad.status_code == 401
    good = c.post("/api/auth/login/verify", json={"code": code(owner.secret, 1)}, headers=csrf(r))
    assert good.status_code == 200, good.text
    assert good.json()["status"] == "ok"
    assert c.get("/api/users").status_code == 200


def test_a_2fa_code_cannot_be_reused(company: Company) -> None:
    owner = owner_with_2fa(company)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    c = company.client
    used = code(owner.secret, 1)
    for expected in (200, 401):
        r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
        v = c.post("/api/auth/login/verify", json={"code": used}, headers=csrf(r))
        assert v.status_code == expected


def test_session_token_changes_after_2fa(company: Company) -> None:
    owner = owner_with_2fa(company)
    before = owner.client.cookies.get(SESSION_COOKIE)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    r = owner.client.post(
        "/api/auth/login", json={"email": company.owner_email, "password": PASSWORD}
    )
    pending = owner.client.cookies.get(SESSION_COOKIE)
    owner.client.post(
        "/api/auth/login/verify", json={"code": code(owner.secret, 1)}, headers=csrf(r)
    )
    after = owner.client.cookies.get(SESSION_COOKIE)
    assert len({before, pending, after}) == 3


def test_2fa_secret_is_stored_encrypted(company: Company, engine: Engine) -> None:
    owner = owner_with_2fa(company)
    with engine.connect() as conn:
        stored = conn.execute(
            text("SELECT totp_secret_enc FROM users WHERE email = :e"),
            {"e": company.owner_email},
        ).scalar_one()
    assert owner.secret.encode() not in bytes(stored)


def test_2fa_setup_cannot_be_restarted_once_on(company: Company) -> None:
    owner = owner_with_2fa(company)
    assert owner.client.post("/api/auth/2fa/setup", headers=owner.headers).status_code == 409


# ---------------------------------------------------------------------------------------------
# Passwords, lockout, sessions
# ---------------------------------------------------------------------------------------------


def test_wrong_password_and_unknown_email_look_the_same(company: Company) -> None:
    c = company.client
    a = c.post("/api/auth/login", json={"email": company.owner_email, "password": "nope nope nope"})
    b = c.post("/api/auth/login", json={"email": "ghost@nowhere.example.com", "password": "x"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json() == {"detail": "Wrong email or password."}


def test_account_locks_after_five_wrong_passwords(company: Company) -> None:
    c = company.client
    for _ in range(5):
        r = c.post("/api/auth/login", json={"email": company.owner_email, "password": "wrong!"})
        assert r.status_code == 401
    r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
    assert r.status_code == 429


def test_failed_logins_are_audited(company: Company, engine: Engine) -> None:
    company.client.post(
        "/api/auth/login", json={"email": company.owner_email, "password": "wrong!"}
    )
    with engine.connect() as conn:
        actions = (
            conn.execute(
                text("SELECT action FROM audit_log WHERE tenant_id = :t ORDER BY id"),
                {"t": company.tenant_id},
            )
            .scalars()
            .all()
        )
    assert actions[:2] == ["user_invited", "tenant_created"]
    assert "invite_accepted" in actions
    assert actions[-1] == "login_failed"


def test_session_cookie_flags(company: Company) -> None:
    r = company.client.post(
        "/api/auth/login", json={"email": company.owner_email, "password": PASSWORD}
    )
    cookies = r.headers.get_list("set-cookie")
    session = next(h for h in cookies if h.startswith(SESSION_COOKIE + "="))
    lowered = session.lower()
    for flag in ("httponly", "secure", "samesite=lax", "path=/"):
        assert flag in lowered
    assert "domain=" not in lowered  # host-only: never shared with other company subdomains


def test_changing_requests_need_the_csrf_token(company: Company) -> None:
    owner = owner_with_2fa(company)
    assert owner.client.post("/api/auth/logout").status_code == 403
    assert (
        owner.client.post("/api/auth/logout", headers={"X-CSRF-Token": "forged"}).status_code == 403
    )
    assert owner.client.post("/api/auth/logout", headers=owner.headers).status_code == 204
    assert owner.client.get("/api/auth/me").status_code == 401


def test_idle_sessions_expire(company: Company, engine: Engine) -> None:
    owner = owner_with_2fa(company)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE sessions SET last_seen_at = now() - interval '2 hours' WHERE tenant_id = :t"
            ),
            {"t": company.tenant_id},
        )
    assert owner.client.get("/api/auth/me").status_code == 401


def test_no_cookie_means_signed_out(company: Company) -> None:
    assert company.client.get("/api/auth/me").status_code == 401


# ---------------------------------------------------------------------------------------------
# Tenant isolation through the API
# ---------------------------------------------------------------------------------------------


def test_session_from_one_company_does_not_work_at_another(
    app: FastAPI, engine: Engine, settings: Settings, company: Company
) -> None:
    owner = owner_with_2fa(company)
    stolen = owner.client.cookies.get(SESSION_COOKIE)
    other = provision_tenant(
        engine, settings, f"other-{uuid.uuid4().hex[:8]}", "Other Co", "CA", "x@other.example.com"
    )
    c = client_for(app, other.slug)
    c.cookies.set(SESSION_COOKIE, stolen, domain=f"{other.slug}.parttrail.app")
    assert c.get("/api/auth/me").status_code == 401
    assert c.get("/api/users").status_code == 401


def test_unknown_company_subdomain(app: FastAPI) -> None:
    r = client_for(app, "no-such-company").post(
        "/api/auth/login", json={"email": "a@b.co", "password": "x"}
    )
    assert r.status_code == 404


def test_invite_link_only_works_at_its_own_company(
    app: FastAPI, engine: Engine, settings: Settings
) -> None:
    a = provision_tenant(
        engine, settings, f"a-{uuid.uuid4().hex[:8]}", "A Co", "CA", "o@a.example.com"
    )
    b = provision_tenant(
        engine, settings, f"b-{uuid.uuid4().hex[:8]}", "B Co", "CA", "o@b.example.com"
    )
    r = client_for(app, b.slug).post(
        "/api/auth/accept-invite",
        json={"token": a.invite_token, "full_name": "Sneaky", "password": PASSWORD},
    )
    assert r.status_code == 410


# ---------------------------------------------------------------------------------------------
# Roles and invites
# ---------------------------------------------------------------------------------------------


def test_sales_user_signs_in_without_2fa_but_cannot_manage_users(
    app: FastAPI, company: Company
) -> None:
    owner = owner_with_2fa(company)
    email = f"sam@{company.slug}.example.com"
    sales = invite_and_join(app, owner, company.slug, email, "sales")
    headers = login_ok(sales, email)
    me = sales.get("/api/auth/me").json()
    assert me["role"] == "sales"
    assert "view_prices" in me["permissions"]
    assert "view_money" not in me["permissions"]
    assert sales.get("/api/users").status_code == 403
    r = sales.post(
        "/api/users/invites", json={"email": "x@y.example.com", "role": "viewer"}, headers=headers
    )
    assert r.status_code == 403


def test_manager_cannot_create_an_owner(app: FastAPI, company: Company) -> None:
    owner = owner_with_2fa(company)
    email = f"max@{company.slug}.example.com"
    manager = invite_and_join(app, owner, company.slug, email, "manager")
    headers = login_ok(manager, email)
    as_owner = manager.post(
        "/api/users/invites", json={"email": "boss@y.example.com", "role": "owner"}, headers=headers
    )
    assert as_owner.status_code == 403
    as_sales = manager.post(
        "/api/users/invites", json={"email": "rep@y.example.com", "role": "sales"}, headers=headers
    )
    assert as_sales.status_code == 201


def test_invite_can_be_used_only_once(app: FastAPI, company: Company) -> None:
    owner = owner_with_2fa(company)
    r = owner.client.post(
        "/api/users/invites",
        json={"email": f"v@{company.slug}.example.com", "role": "viewer"},
        headers=owner.headers,
    )
    token = r.json()["invite_url"].split("#token=", 1)[1]
    body = {"token": token, "full_name": "Vic", "password": PASSWORD}
    fresh = client_for(app, company.slug)
    assert fresh.post("/api/auth/accept-invite", json=body).status_code == 200
    assert fresh.post("/api/auth/accept-invite", json=body).status_code == 410


def test_expired_invite_is_refused(app: FastAPI, company: Company, engine: Engine) -> None:
    owner = owner_with_2fa(company)
    r = owner.client.post(
        "/api/users/invites",
        json={"email": f"late@{company.slug}.example.com", "role": "viewer"},
        headers=owner.headers,
    )
    token = r.json()["invite_url"].split("#token=", 1)[1]
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE invites SET expires_at = now() - interval '1 minute' WHERE tenant_id = :t"
            ),
            {"t": company.tenant_id},
        )
    fresh = client_for(app, company.slug)
    body = {"token": token, "full_name": "Late", "password": PASSWORD}
    assert fresh.post("/api/auth/accept-invite", json=body).status_code == 410


def test_weak_password_is_refused_with_a_reason(app: FastAPI, company: Company) -> None:
    owner = owner_with_2fa(company)
    r = owner.client.post(
        "/api/users/invites",
        json={"email": f"w@{company.slug}.example.com", "role": "viewer"},
        headers=owner.headers,
    )
    token = r.json()["invite_url"].split("#token=", 1)[1]
    fresh = client_for(app, company.slug)
    weak = fresh.post(
        "/api/auth/accept-invite", json={"token": token, "full_name": "W", "password": "short"}
    )
    assert weak.status_code == 422
    assert "at least 12" in weak.json()["detail"]
    # The invite was not used up by the failed attempt.
    ok = fresh.post(
        "/api/auth/accept-invite", json={"token": token, "full_name": "W", "password": PASSWORD}
    )
    assert ok.status_code == 200


def test_cannot_invite_an_existing_user(company: Company) -> None:
    owner = owner_with_2fa(company)
    r = owner.client.post(
        "/api/users/invites",
        json={"email": company.owner_email.upper(), "role": "viewer"},
        headers=owner.headers,
    )
    assert r.status_code == 409


@pytest.mark.parametrize("email", ["not-an-email", "a@b", "@example.com", "a b@example.com"])
def test_invite_needs_a_valid_email(company: Company, email: str) -> None:
    owner = owner_with_2fa(company)
    r = owner.client.post(
        "/api/users/invites", json={"email": email, "role": "viewer"}, headers=owner.headers
    )
    assert r.status_code == 422


# ---------------------------------------------------------------------------------------------
# Admin command
# ---------------------------------------------------------------------------------------------


def test_cli_creates_company_and_prints_owner_link(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    monkeypatch.setenv("PARTTRAIL_BASE_DOMAIN", "localhost")
    monkeypatch.setenv("PARTTRAIL_PUBLIC_PORT", "5173")
    slug = f"cli-{uuid.uuid4().hex[:8]}"
    assert (
        cli_main(
            [
                "create-tenant",
                "--slug",
                slug,
                "--name",
                "CLI Co",
                "--owner-email",
                "o@cli.example.com",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert f"http://{slug}.localhost:5173/accept-invite#token=" in out
