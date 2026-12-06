"""Less common sign-in paths: wrong order of steps, lockout mid-2FA, duplicate invites."""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from app import audit
from app.db.session import no_tenant_transaction, tenant_transaction
from app.security import build_cipher, reseal_tenant

from .helpers import PASSWORD, Company, client_for, code, csrf, owner_with_2fa

pytestmark = pytest.mark.db


def pending_login(company: Company) -> dict[str, str]:
    owner = owner_with_2fa(company)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    r = company.client.post(
        "/api/auth/login", json={"email": company.owner_email, "password": PASSWORD}
    )
    assert r.json()["status"] == "mfa_required"
    return csrf(r)


def test_code_step_when_already_signed_in(company: Company) -> None:
    owner = owner_with_2fa(company)
    r = owner.client.post("/api/auth/login/verify", json={"code": "123456"}, headers=owner.headers)
    assert r.status_code == 409


def test_code_step_after_account_locked_ends_the_session(company: Company, engine: Engine) -> None:
    headers = pending_login(company)
    with company.admin.begin() as conn:
        conn.execute(
            text("UPDATE users SET locked_until = now() + interval '15 minutes' WHERE email = :e"),
            {"e": company.owner_email},
        )
    r = company.client.post("/api/auth/login/verify", json={"code": "123456"}, headers=headers)
    assert r.status_code == 429
    assert company.client.get("/api/auth/me").status_code == 401


def test_2fa_setup_is_not_allowed_while_waiting_for_a_code(company: Company) -> None:
    headers = pending_login(company)
    assert company.client.post("/api/auth/2fa/setup", headers=headers).status_code == 403


def test_turning_on_2fa_twice(company: Company) -> None:
    owner = owner_with_2fa(company)
    r = owner.client.post(
        "/api/auth/2fa/enable", json={"code": code(owner.secret, 1)}, headers=owner.headers
    )
    assert r.status_code == 409


def test_turning_on_2fa_before_setup(company: Company) -> None:
    c = company.client
    r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
    enable = c.post("/api/auth/2fa/enable", json={"code": "123456"}, headers=csrf(r))
    assert enable.status_code == 400
    assert "setup first" in enable.json()["detail"]


def test_wrong_code_while_turning_on_2fa(company: Company) -> None:
    c = company.client
    r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
    secret = c.post("/api/auth/2fa/setup", headers=csrf(r)).json()["secret"]
    right = code(secret)
    bad = right[:-1] + str((int(right[-1]) + 5) % 10)
    enable = c.post("/api/auth/2fa/enable", json={"code": bad}, headers=csrf(r))
    assert enable.status_code == 401
    assert c.get("/api/auth/me").json()["totp_enabled"] is False


def test_active_sessions_record_when_they_were_last_used(company: Company, engine: Engine) -> None:
    owner = owner_with_2fa(company)
    with company.admin.begin() as conn:
        conn.execute(
            text(
                "UPDATE sessions SET last_seen_at = now() - interval '5 minutes' "
                "WHERE tenant_id = :t"
            ),
            {"t": company.tenant_id},
        )
    assert owner.client.get("/api/auth/me").status_code == 200
    with company.admin.connect() as conn:
        age = conn.execute(
            text(
                "SELECT extract(epoch FROM now() - max(last_seen_at)) FROM sessions "
                "WHERE tenant_id = :t"
            ),
            {"t": company.tenant_id},
        ).scalar_one()
    assert age < 60


def test_second_invite_for_the_same_person_is_refused_after_the_first_is_used(
    app: FastAPI, company: Company
) -> None:
    owner = owner_with_2fa(company)
    email = f"twice@{company.slug}.example.com"
    links = [
        owner.client.post(
            "/api/users/invites", json={"email": email, "role": "viewer"}, headers=owner.headers
        ).json()["invite_url"]
        for _ in range(2)
    ]
    fresh = client_for(app, company.slug)
    tokens = [link.split("#token=", 1)[1] for link in links]
    first = fresh.post(
        "/api/auth/accept-invite",
        json={"token": tokens[0], "full_name": "Twice", "password": PASSWORD},
    )
    second = fresh.post(
        "/api/auth/accept-invite",
        json={"token": tokens[1], "full_name": "Twice", "password": PASSWORD},
    )
    assert first.status_code == 200
    assert second.status_code == 409


def test_anchoring_an_empty_log_does_nothing(app: FastAPI, company: Company) -> None:
    # A second tenant row inside the company's database has an empty log of its own.
    with no_tenant_transaction(company.engine) as conn:
        tid = conn.execute(
            text("SELECT create_tenant(:s, 'Quiet Co')"), {"s": f"quiet-{uuid.uuid4().hex[:8]}"}
        ).scalar_one()
    with tenant_transaction(company.engine, tid) as conn:
        assert audit.anchor(conn, app.state.audit_signer, tid) is None


def test_reseal_skips_values_already_on_the_newest_key(
    company: Company, engine: Engine, app: FastAPI
) -> None:
    owner_with_2fa(company)
    cipher = build_cipher(app.state.settings)
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        assert reseal_tenant(conn, cipher, company.tenant_id) == 0
