"""Sign-in, 2FA, roles and invites, end to end through the HTTP API on a real database."""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from app import provisioning
from app.cli import main as cli_main
from app.companies import CompanyDatabases, Directory
from app.core.config import Settings

from .conftest import DB_URL, SeededTenant
from .helpers import (
    PASSWORD,
    SESSION_COOKIE,
    TEMPLATE,
    Company,
    client_for,
    code,
    csrf,
    invite_and_join,
    login_ok,
    owner_with_2fa,
    wrong,
)

pytestmark = pytest.mark.db

Extra = Callable[[str], tuple[Company, str]]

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
    with company.admin.connect() as conn:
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
    with company.admin.connect() as conn:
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
    with company.admin.begin() as conn:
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
    app: FastAPI, company: Company, extra_companies: Extra
) -> None:
    owner = owner_with_2fa(company)
    stolen = owner.client.cookies.get(SESSION_COOKIE)
    other, _ = extra_companies("Other Co")
    c = client_for(app, other.slug)
    c.cookies.set(SESSION_COOKIE, stolen, domain=f"{other.slug}.parttrail.app")
    assert c.get("/api/auth/me").status_code == 401
    assert c.get("/api/users").status_code == 401


def test_unknown_company_subdomain(app: FastAPI) -> None:
    r = client_for(app, "no-such-company").post(
        "/api/auth/login", json={"email": "a@b.co", "password": "x"}
    )
    assert r.status_code == 404


def test_invite_link_only_works_at_its_own_company(app: FastAPI, extra_companies: Extra) -> None:
    _, a_token = extra_companies("A Co")
    b, _ = extra_companies("B Co")
    r = client_for(app, b.slug).post(
        "/api/auth/accept-invite",
        json={"token": a_token, "full_name": "Sneaky", "password": PASSWORD},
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
    with company.admin.begin() as conn:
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
    settings: Settings,
    engine: Engine,
    databases: CompanyDatabases,
    directory: Directory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    monkeypatch.setenv("PARTTRAIL_BASE_DOMAIN", "localhost")
    monkeypatch.setenv("PARTTRAIL_PUBLIC_PORT", "5173")
    # No template here: the new database is migrated from scratch, the slower path.
    monkeypatch.delenv("PARTTRAIL_COMPANY_TEMPLATE_DB", raising=False)
    slug = f"cli-{uuid.uuid4().hex[:8]}"
    args = ["create-company", "--slug", slug, "--name", "CLI Co", "--owner-email", "o@cli.test"]
    assert cli_main([*args, "--feature", "early_updates"]) == 0
    out = capsys.readouterr().out
    assert f"http://{slug}.localhost:5173/accept-invite#token=" in out
    made = directory.by_slug(slug)
    assert made is not None and made.has("early_updates")
    try:
        assert cli_main(args) == 1
        assert "already in use" in capsys.readouterr().out
        assert cli_main(["reset-logins"]) == 0
        assert f"{slug}: login reset." in capsys.readouterr().out
        with databases.engine(made).connect() as conn:  # the password still works
            assert conn.execute(text("SELECT current_database()")).scalar_one() == made.db_name
        monkeypatch.setenv("PARTTRAIL_COMPANY_TEMPLATE_DB", TEMPLATE)
        assert cli_main(["migrate"]) == 0
        updated = [x for x in capsys.readouterr().out.splitlines() if x.endswith("up to date.")]
        assert updated[0] == f"{slug}: up to date."  # early-update companies go first
    finally:
        databases.forget(made)
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM companies WHERE id = :i"), {"i": made.id})
        provisioning.drop_database(settings, made.db_name)


def test_cli_reports_a_failed_migration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    monkeypatch.setattr(
        provisioning,
        "migrate_all",
        lambda *_a, **_k: provisioning.MigrationReport(["early-co"], "broken-co"),
    )
    assert cli_main(["migrate"]) == 1
    out = capsys.readouterr().out
    assert "early-co: up to date." in out and "broken-co: FAILED" in out


def test_migrations_stop_at_the_first_failing_company(
    settings: Settings, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    def migrate(url: object) -> None:
        if tenant_b.db_name in str(url):
            raise RuntimeError("broken migration")

    companies = sorted([tenant_a.record, tenant_b.record], key=lambda c: c.slug)
    report = provisioning.migrate_all(settings, companies, migrate=migrate)
    assert report.failed == tenant_b.slug
    assert report.updated == [c.slug for c in companies[: companies.index(tenant_b.record)]]


def test_sign_in_is_logged_without_personal_data(company: Company) -> None:
    import io
    import json
    import logging

    buffer = io.StringIO()
    handler = next(h for h in logging.getLogger().handlers if h.get_name() == "parttrail")
    handler.setStream(buffer)  # type: ignore[attr-defined]
    company.client.post(
        "/api/auth/login", json={"email": company.owner_email, "password": "wrong password!"}
    )
    owner_with_2fa(company)
    out = buffer.getvalue()
    events = [json.loads(x) for x in out.splitlines() if x.strip()]
    names = [e["event"] for e in events]
    assert "audit.login_failed" in names
    assert "audit.2fa_enabled" in names
    assert "http.request" in names
    assert company.owner_email not in out
    assert PASSWORD not in out
    assert "wrong password!" not in out
    signed_in = [e for e in events if e["event"] == "http.request" and e.get("user")]
    assert signed_in  # requests made while signed in name the user (by id)


def test_cli_migrates_a_new_database(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A first `migrate` on an empty server: the companies list doesn't exist until the platform
    # migration has run, so it must run before the list is read.
    from sqlalchemy import make_url

    fresh = f"parttrail_fresh_{uuid.uuid4().hex[:8]}_test"
    template = f"{fresh}_template"
    admin = provisioning._admin(make_url(DB_URL))  # autocommit: CREATE DATABASE needs it
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{fresh}"')
    admin.dispose()
    monkeypatch.setenv(
        "PARTTRAIL_DATABASE_URL", make_url(DB_URL).set(database=fresh).render_as_string(False)
    )
    monkeypatch.setenv("PARTTRAIL_COMPANY_TEMPLATE_DB", template)
    try:
        assert cli_main(["migrate"]) == 0, capsys.readouterr().out
    finally:
        provisioning.drop_database(settings, template)
        provisioning.drop_database(settings, fresh)
