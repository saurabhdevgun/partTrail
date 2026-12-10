"""Losing the phone with the authenticator app: recovery codes, a reset by an owner or manager,
and the operator's reset command for an owner with no codes left."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth import service
from app.cli import main as cli_main

from .conftest import DB_URL
from .helpers import (
    PASSWORD,
    Company,
    SignedIn,
    code,
    csrf,
    invite_and_join,
    login_ok,
    owner_with_2fa,
)

pytestmark = pytest.mark.db

CODE_SHAPE = re.compile(r"^[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}$")


def turn_on_2fa(client: TestClient, headers: dict[str, str]) -> tuple[str, list[str]]:
    """Opt in to 2FA from a signed-in session. Returns (secret, recovery codes)."""
    secret = client.post("/api/auth/2fa/setup", headers=headers).json()["secret"]
    r = client.post("/api/auth/2fa/enable", json={"code": code(secret)}, headers=headers)
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


def password_step(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.json()["status"] == "mfa_required"
    return csrf(r)


def stored_codes(company: Company) -> list[bytes]:
    with company.admin.connect() as conn:
        rows = conn.execute(text("SELECT code_hash FROM recovery_codes")).scalars().all()
    return [bytes(r) for r in rows]


def actions(company: Company) -> list[str]:
    with company.admin.connect() as conn:
        return list(conn.execute(text("SELECT action FROM audit_log ORDER BY seq")).scalars().all())


def owner_codes(company: Company) -> tuple[SignedIn, list[str]]:
    c = company.client
    r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
    secret = c.post("/api/auth/2fa/setup", headers=csrf(r)).json()["secret"]
    enabled = c.post("/api/auth/2fa/enable", json={"code": code(secret)}, headers=csrf(r))
    return SignedIn(c, csrf(enabled), secret), enabled.json()["recovery_codes"]


# ---------------------------------------------------------------------------------------------
# Recovery codes
# ---------------------------------------------------------------------------------------------


def test_turning_on_2fa_gives_ten_recovery_codes_stored_only_as_hashes(company: Company) -> None:
    _, codes = owner_codes(company)
    assert len(codes) == 10 and len(set(codes)) == 10
    assert all(CODE_SHAPE.match(c) for c in codes)
    stored = stored_codes(company)
    assert len(stored) == 10
    for c in codes:
        assert not any(c.encode() in s or c.replace("-", "").encode() in s for s in stored)


def test_codes_are_not_shown_again_on_a_normal_sign_in(company: Company) -> None:
    owner, _ = owner_codes(company)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    headers = password_step(owner.client, company.owner_email)
    r = owner.client.post(
        "/api/auth/login/verify", json={"code": code(owner.secret, 1)}, headers=headers
    )
    assert r.status_code == 200
    assert r.json()["recovery_codes"] is None


def test_owner_signs_in_with_a_recovery_code_and_sets_up_a_new_app(company: Company) -> None:
    owner, codes = owner_codes(company)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    c = owner.client
    headers = password_step(c, company.owner_email)
    # Typed loosely: upper case, spaces instead of dashes.
    r = c.post(
        "/api/auth/login/verify",
        json={"code": codes[3].upper().replace("-", " ")},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "mfa_setup_required"
    me = c.get("/api/auth/me").json()
    assert me["totp_enabled"] is False and me["permissions"] == []
    assert stored_codes(company) == []  # the rest stop working: a new set comes with the new app
    secret = c.post("/api/auth/2fa/setup", headers=csrf(r)).json()["secret"]
    assert secret != owner.secret
    again = c.post("/api/auth/2fa/enable", json={"code": code(secret)}, headers=csrf(r))
    assert again.json()["status"] == "ok"
    fresh = again.json()["recovery_codes"]
    assert len(fresh) == 10 and not set(fresh) & set(codes)
    assert "2fa_recovery_code_used" in actions(company)


def test_a_wrong_recovery_code_is_refused_and_counts_towards_the_lock(company: Company) -> None:
    owner, codes = owner_codes(company)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    c = owner.client
    headers = password_step(c, company.owner_email)
    bad = c.post("/api/auth/login/verify", json={"code": "abcd-efgh-jkmn"}, headers=headers)
    assert bad.status_code == 401
    assert "recovery code" in bad.json()["detail"]
    with company.admin.connect() as conn:
        failed = conn.execute(text("SELECT failed_login_count FROM users")).scalar_one()
    assert failed == 1
    assert len(stored_codes(company)) == 10
    good = c.post("/api/auth/login/verify", json={"code": codes[0]}, headers=headers)
    assert good.status_code == 200


def test_staff_who_chose_2fa_are_signed_in_by_a_recovery_code(
    app: FastAPI, company: Company
) -> None:
    owner = owner_with_2fa(company)
    email = f"sam@{company.slug}.example.com"
    sales = invite_and_join(app, owner, company.slug, email, "sales")
    _, codes = turn_on_2fa(sales, login_ok(sales, email))
    sales.cookies.clear()  # a new device: signed out
    headers = password_step(sales, email)
    r = sales.post("/api/auth/login/verify", json={"code": codes[0]}, headers=headers)
    assert r.json()["status"] == "ok"  # their role doesn't need 2FA, so they're in, with it off
    me = sales.get("/api/auth/me").json()
    assert me["totp_enabled"] is False and "view_prices" in me["permissions"]


def test_recovery_code_shape() -> None:
    assert not service.is_recovery_code("123456")
    assert not service.is_recovery_code("123 456")
    assert service.is_recovery_code("abcd-efgh-jkmn")
    assert service.is_recovery_code("1234567")


# ---------------------------------------------------------------------------------------------
# Reset by an owner or manager
# ---------------------------------------------------------------------------------------------


def test_owner_resets_a_managers_2fa(app: FastAPI, company: Company) -> None:
    owner = owner_with_2fa(company)
    email = f"max@{company.slug}.example.com"
    manager = invite_and_join(app, owner, company.slug, email, "manager")
    turn_on_2fa(manager, login_ok(manager, email))
    people = {p["email"]: p for p in owner.client.get("/api/users").json()}
    assert people[email]["totp_enabled"] is True
    r = owner.client.post(f"/api/users/{people[email]['id']}/reset-2fa", headers=owner.headers)
    assert r.status_code == 204, r.text
    assert manager.get("/api/auth/me").status_code == 401  # signed out everywhere
    login_ok(manager, email)  # and back in with just the password: managers don't need 2FA
    assert manager.get("/api/auth/me").json()["totp_enabled"] is False
    with company.admin.connect() as conn:
        row = conn.execute(
            text(
                "SELECT actor_user_id IS NOT NULL AS by_someone, entity_id FROM audit_log "
                "WHERE action = '2fa_reset'"
            )
        ).one()
    assert row.by_someone and row.entity_id == people[email]["id"]


def test_who_can_reset_whom(app: FastAPI, company: Company) -> None:
    owner = owner_with_2fa(company)
    email = f"max@{company.slug}.example.com"
    manager = invite_and_join(app, owner, company.slug, email, "manager")
    headers = login_ok(manager, email)
    people = {p["email"]: p["id"] for p in owner.client.get("/api/users").json()}
    owner_id = people[company.owner_email]

    own = owner.client.post(f"/api/users/{owner_id}/reset-2fa", headers=owner.headers)
    assert own.status_code == 400 and "recovery codes" in own.json()["detail"]
    up = manager.post(f"/api/users/{owner_id}/reset-2fa", headers=headers)
    assert up.status_code == 403
    nobody = owner.client.post(
        "/api/users/00000000-0000-0000-0000-000000000000/reset-2fa", headers=owner.headers
    )
    assert nobody.status_code == 404
    assert owner.client.get("/api/auth/me").json()["totp_enabled"] is True


# ---------------------------------------------------------------------------------------------
# The operator's command
# ---------------------------------------------------------------------------------------------


def test_cli_resets_an_owner_with_no_codes_left(
    company: Company, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    owner = owner_with_2fa(company)
    with company.admin.begin() as conn:
        conn.execute(text("UPDATE users SET locked_until = now() + interval '10 minutes'"))
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    args = ["reset-2fa", "--slug", company.slug, "--email"]
    assert cli_main([*args, company.owner_email.upper()]) == 0
    assert "reset for" in capsys.readouterr().out
    assert owner.client.get("/api/auth/me").status_code == 401
    r = company.client.post(
        "/api/auth/login", json={"email": company.owner_email, "password": PASSWORD}
    )
    assert r.json()["status"] == "mfa_setup_required"  # unlocked, and straight to a new app
    with company.admin.connect() as conn:
        details = conn.execute(
            text("SELECT details FROM audit_log WHERE action = '2fa_reset'")
        ).scalar_one()
    assert details == {"by": "operator"}

    assert cli_main([*args, "nobody@example.com"]) == 1
    assert "nobody with the email" in capsys.readouterr().out
