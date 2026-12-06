"""Connecting QuickBooks end to end: Intuit is faked, everything else is real."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.cli import main as cli_main
from app.cli import provision_tenant
from app.db.session import tenant_transaction
from app.quickbooks import connection as qbo
from app.quickbooks.oauth import IntuitOAuth
from tests.fake_intuit import CLIENT_ID, CLIENT_SECRET, FakeIntuit, fault

from .conftest import DB_URL
from .helpers import (
    PASSWORD,
    Company,
    SignedIn,
    client_for,
    code,
    csrf,
    invite_and_join,
    login_ok,
    owner_with_2fa,
)

pytestmark = pytest.mark.db

REALM = "9130350000000042"
BASE = "/api/integrations/quickbooks"


@pytest.fixture
def intuit(app: FastAPI) -> Iterator[FakeIntuit]:
    # Each test gets its own QuickBooks company id: one can only ever link to one account.
    fake = FakeIntuit(redirect_uri=app.state.settings.qbo_callback_url)
    fake.realm = str(9130350000000000 + uuid.uuid4().int % 10**9)
    fake.add_company(fake.realm, "Sandbox Trucks Ltd")
    previous = app.state.http
    app.state.http = fake.client()
    yield fake
    app.state.http = previous


def start(owner: SignedIn) -> str:
    r = owner.client.post(f"{BASE}/connect", headers=owner.headers)
    assert r.status_code == 200, r.text
    url = urlparse(r.json()["authorize_url"])
    assert url.netloc == "appcenter.intuit.com"
    return parse_qs(url.query)["state"][0]


def intuit_sends_back(app: FastAPI, state: str, **params: str) -> httpx.Response:
    """Intuit redirects the browser to our main site with these query parameters."""
    site = TestClient(app, base_url="https://parttrail.app")
    return site.get(f"{BASE}/callback", params={"state": state, **params}, follow_redirects=False)


def connect(
    app: FastAPI, owner: SignedIn, intuit: FakeIntuit, realm: str = "", **extra: str
) -> httpx.Response:
    realm = realm or intuit.realm
    state = start(owner)
    bounce = intuit_sends_back(app, state, code=intuit.issue_code(realm), realmId=realm, **extra)
    assert bounce.status_code == 303, bounce.text
    return owner.client.get(bounce.headers["location"], follow_redirects=False)


def outcome(response: httpx.Response) -> dict[str, str]:
    assert response.status_code == 303, response.text
    location = urlparse(response.headers["location"])
    assert location.path == "/settings/quickbooks"
    return {k: v[0] for k, v in parse_qs(location.query).items()}


def oauth_for(app: FastAPI, intuit: FakeIntuit) -> IntuitOAuth:
    return IntuitOAuth(intuit.client(), CLIENT_ID, CLIENT_SECRET, intuit.redirect_uri)


# ---------------------------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------------------------


def test_owner_connects_quickbooks(
    app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine
) -> None:
    owner = owner_with_2fa(company)
    assert owner.client.get(BASE).json()["status"] == "disconnected"

    result = connect(app, owner, intuit)

    assert outcome(result) == {"connected": "1"}
    assert urlparse(result.headers["location"]).netloc == f"{company.slug}.parttrail.app"
    status = owner.client.get(BASE).json()
    assert status["status"] == "connected"
    assert status["company_name"] == "Sandbox Trucks Ltd"
    assert status["environment"] == "sandbox"


def test_callback_sends_browser_to_the_company_site(
    app: FastAPI, company: Company, intuit: FakeIntuit
) -> None:
    owner = owner_with_2fa(company)
    state = start(owner)
    bounce = intuit_sends_back(app, state, code="abc", realmId=intuit.realm)
    location = urlparse(bounce.headers["location"])
    assert location.netloc == f"{company.slug}.parttrail.app"
    assert location.path == f"{BASE}/finish"
    assert parse_qs(location.query)["state"] == [state]


def test_tokens_are_sealed_with_the_company_key(
    app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT access_token_enc, refresh_token_enc, realm_id_enc, realm_hash "
                "FROM qbo_connections WHERE tenant_id = :t"
            ),
            {"t": company.tenant_id},
        ).one()
    sealed_values = (row.access_token_enc, row.refresh_token_enc, row.realm_id_enc)
    for sealed in map(bytes, sealed_values):
        assert sealed[0] == 2
        assert not any(t.encode() in sealed for t in intuit.access_tokens)
        assert not any(t.encode() in sealed for t in intuit.refresh_tokens)
        assert intuit.realm.encode() not in sealed
    # Intuit requires the realmId encrypted at rest; lookups use a keyed fingerprint.
    assert bytes(row.realm_hash) == app.state.realm_index.digest(intuit.realm)
    assert intuit.realm.encode() not in bytes(row.realm_hash)


def test_connecting_is_audited(
    app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT entity_id, details FROM audit_log WHERE tenant_id = :t "
                "AND action = 'quickbooks_connected'"
            ),
            {"t": company.tenant_id},
        ).one()
    assert row.entity_id is None  # the realmId never leaves the encrypted column
    assert row.details == {"environment": "sandbox"}


def test_company_name_is_optional(app: FastAPI, company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    intuit.api_script = [fault(403, "Forbidden", "No access to CompanyInfo", "003100")]
    assert outcome(connect(app, owner, intuit)) == {"connected": "1"}
    assert owner.client.get(BASE).json()["company_name"] is None


def test_reconnecting_the_same_company_is_fine(
    app: FastAPI, company: Company, intuit: FakeIntuit
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    assert outcome(connect(app, owner, intuit)) == {"connected": "1"}


# ---------------------------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["", "no-dot", "acme.short", "Bad_Slug.aaaaaaaaaaaaaaaaaaaaaaaa"])
def test_callback_refuses_malformed_state(app: FastAPI, state: str) -> None:
    assert intuit_sends_back(app, state, code="x", realmId=REALM).status_code == 400


def test_callback_refuses_unknown_company(app: FastAPI) -> None:
    state = "no-such-company." + "a" * 40
    assert intuit_sends_back(app, state, code="x", realmId=REALM).status_code == 400


def test_state_works_only_once(app: FastAPI, company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    state = start(owner)
    bounce = intuit_sends_back(
        app, state, code=intuit.issue_code(intuit.realm), realmId=intuit.realm
    )
    first = owner.client.get(bounce.headers["location"], follow_redirects=False)
    again = owner.client.get(bounce.headers["location"], follow_redirects=False)
    assert outcome(first) == {"connected": "1"}
    assert outcome(again) == {"error": "expired"}


def test_state_expires(app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine) -> None:
    owner = owner_with_2fa(company)
    state = start(owner)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE oauth_states SET expires_at = now() - interval '1 second' "
                "WHERE tenant_id = :t"
            ),
            {"t": company.tenant_id},
        )
    bounce = intuit_sends_back(
        app, state, code=intuit.issue_code(intuit.realm), realmId=intuit.realm
    )
    finish = owner.client.get(bounce.headers["location"], follow_redirects=False)
    assert outcome(finish) == {"error": "expired"}


def test_another_persons_link_cannot_be_finished(
    app: FastAPI, company: Company, intuit: FakeIntuit
) -> None:
    owner = owner_with_2fa(company)
    email = f"second-owner@{company.slug}.example.com"
    other = invite_and_join(app, owner, company.slug, email, "owner")
    r = other.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    secret = other.post("/api/auth/2fa/setup", headers=csrf(r)).json()["secret"]
    other.post("/api/auth/2fa/enable", json={"code": code(secret)}, headers=csrf(r))

    state = start(owner)  # the first owner starts...
    bounce = intuit_sends_back(
        app, state, code=intuit.issue_code(intuit.realm), realmId=intuit.realm
    )
    finish = other.get(bounce.headers["location"], follow_redirects=False)  # ...someone else ends
    assert outcome(finish) == {"error": "wrong_user"}
    assert owner.client.get(BASE).json()["status"] == "disconnected"


def test_state_from_another_company_is_refused(
    app: FastAPI, company: Company, intuit: FakeIntuit
) -> None:
    owner = owner_with_2fa(company)
    state = start(owner)
    forged = "some-other-co." + state.split(".", 1)[1]
    r = owner.client.get(
        f"{BASE}/finish",
        params={"state": forged, "code": "x", "realmId": intuit.realm},
        follow_redirects=False,
    )
    assert outcome(r) == {"error": "expired"}


def test_user_says_no_at_intuit(app: FastAPI, company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    state = start(owner)
    bounce = intuit_sends_back(app, state, error="access_denied")
    finish = owner.client.get(bounce.headers["location"], follow_redirects=False)
    assert outcome(finish) == {"error": "denied"}


def test_missing_code_from_intuit(app: FastAPI, company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    state = start(owner)
    bounce = intuit_sends_back(app, state, realmId=intuit.realm)
    finish = owner.client.get(bounce.headers["location"], follow_redirects=False)
    assert outcome(finish) == {"error": "failed"}


def test_code_rejected_by_intuit(app: FastAPI, company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    state = start(owner)
    bounce = intuit_sends_back(app, state, code="made-up-code", realmId=intuit.realm)
    finish = owner.client.get(bounce.headers["location"], follow_redirects=False)
    assert outcome(finish) == {"error": "expired"}


def test_intuit_is_down(app: FastAPI, company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    intuit.token_endpoint_down = True
    assert outcome(connect(app, owner, intuit)) == {"error": "intuit_unavailable"}


def test_quickbooks_company_already_linked_elsewhere(
    app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    # A second PartTrail company tries to link the same QuickBooks company.
    other = provision_tenant(
        engine,
        app.state.settings,
        f"dup-{uuid.uuid4().hex[:8]}",
        "Dup Co",
        "CA",
        "o@dup.example.com",
    )
    second = Company(other.slug, other.tenant_id, client_for(app, other.slug), "o@dup.example.com")
    second.client.post(
        "/api/auth/accept-invite",
        json={"token": other.invite_token, "full_name": "Dup", "password": PASSWORD},
    )
    dup_owner = owner_with_2fa(second)
    assert outcome(connect(app, dup_owner, intuit)) == {"error": "other_account"}


def test_cannot_switch_to_a_different_quickbooks_company(
    app: FastAPI, company: Company, intuit: FakeIntuit
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    other_realm = str(int(intuit.realm) + 1)
    intuit.add_company(other_realm, "Another Books Inc")
    result = connect(app, owner, intuit, realm=other_realm)
    assert outcome(result) == {"error": "different_company"}


def test_sales_cannot_connect_but_can_see_status(
    app: FastAPI, company: Company, intuit: FakeIntuit
) -> None:
    owner = owner_with_2fa(company)
    email = f"rep@{company.slug}.example.com"
    sales = invite_and_join(app, owner, company.slug, email, "sales")
    headers = login_ok(sales, email)
    assert sales.post(f"{BASE}/connect", headers=headers).status_code == 403
    assert sales.post(f"{BASE}/disconnect", headers=headers).status_code == 403
    assert sales.get(BASE).status_code == 200


def test_connect_needs_the_csrf_token(app: FastAPI, company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    assert owner.client.post(f"{BASE}/connect").status_code == 403


# ---------------------------------------------------------------------------------------------
# Tokens over time
# ---------------------------------------------------------------------------------------------


def test_expiring_access_token_is_refreshed(
    app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    old_refresh = set(intuit.refresh_tokens)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE qbo_connections SET access_token_expires_at = now() + interval '1 minute' "
                "WHERE tenant_id = :t"
            ),
            {"t": company.tenant_id},
        )
    with tenant_transaction(engine, company.tenant_id) as conn:
        access = qbo.access_token(conn, app.state.cipher, oauth_for(app, intuit), company.tenant_id)
    assert access is not None
    assert access.realm_id == intuit.realm
    assert intuit.access_tokens[access.access_token] == intuit.realm
    assert not (old_refresh & set(intuit.refresh_tokens))  # Intuit rotated the refresh token
    with tenant_transaction(engine, company.tenant_id) as conn:
        again = qbo.access_token(conn, app.state.cipher, oauth_for(app, intuit), company.tenant_id)
    assert again is not None
    assert again.access_token == access.access_token  # still fresh: no new refresh


def test_force_refresh(app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    oauth = oauth_for(app, intuit)
    with tenant_transaction(engine, company.tenant_id) as conn:
        first = qbo.access_token(conn, app.state.cipher, oauth, company.tenant_id)
        second = qbo.access_token(
            conn, app.state.cipher, oauth, company.tenant_id, force_refresh=True
        )
    assert first is not None and second is not None
    assert first.access_token != second.access_token


def test_revoked_access_asks_the_owner_to_reconnect(
    app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    intuit.refresh_tokens.clear()  # e.g. the owner removed PartTrail inside QuickBooks
    oauth = oauth_for(app, intuit)
    with tenant_transaction(engine, company.tenant_id) as conn:
        result = qbo.access_token(
            conn, app.state.cipher, oauth, company.tenant_id, force_refresh=True
        )
    assert result is None
    assert owner.client.get(BASE).json()["status"] == "needs_reauth"
    with (
        pytest.raises(qbo.NeedsReconnect),
        tenant_transaction(engine, company.tenant_id) as conn,
    ):
        qbo.access_token(conn, app.state.cipher, oauth, company.tenant_id)
    assert outcome(connect(app, owner, intuit)) == {"connected": "1"}
    assert owner.client.get(BASE).json()["status"] == "connected"


def test_no_connection(app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine) -> None:
    owner_with_2fa(company)
    with pytest.raises(qbo.NotConnected), tenant_transaction(engine, company.tenant_id) as conn:
        qbo.access_token(conn, app.state.cipher, oauth_for(app, intuit), company.tenant_id)


def test_disconnect(app: FastAPI, company: Company, intuit: FakeIntuit, engine: Engine) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    live_refresh = set(intuit.refresh_tokens)
    r = owner.client.post(f"{BASE}/disconnect", headers=owner.headers)
    assert r.status_code == 204
    assert set(intuit.revoked) == live_refresh
    assert intuit.refresh_tokens == {}  # our access is gone at Intuit too
    assert owner.client.get(BASE).json()["status"] == "disconnected"
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT access_token_enc, refresh_token_enc FROM qbo_connections "
                "WHERE tenant_id = :t"
            ),
            {"t": company.tenant_id},
        ).one()
    assert row == (None, None)
    assert owner.client.post(f"{BASE}/disconnect", headers=owner.headers).status_code == 204
    with (
        pytest.raises(qbo.NotConnected),
        tenant_transaction(engine, company.tenant_id) as conn,
    ):
        qbo.access_token(conn, app.state.cipher, oauth_for(app, intuit), company.tenant_id)


def test_disconnect_when_never_connected(company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    assert owner.client.post(f"{BASE}/disconnect", headers=owner.headers).status_code == 404


def test_disconnect_still_works_when_intuit_is_down(
    app: FastAPI, company: Company, intuit: FakeIntuit
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    intuit.token_endpoint_down = True
    intuit.refresh_tokens.clear()
    assert owner.client.post(f"{BASE}/disconnect", headers=owner.headers).status_code == 204
    assert owner.client.get(BASE).json()["status"] == "disconnected"


def test_key_rotation_reseals_quickbooks_tokens(
    app: FastAPI,
    company: Company,
    intuit: FakeIntuit,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = owner_with_2fa(company)
    connect(app, owner, intuit)
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    assert cli_main(["rotate-key", "--slug", company.slug]) == 0
    with engine.connect() as conn:
        sealed = bytes(
            conn.execute(
                text("SELECT refresh_token_enc FROM qbo_connections WHERE tenant_id = :t"),
                {"t": company.tenant_id},
            ).scalar_one()
        )
    assert int.from_bytes(sealed[1:5], "big") == 2
    with tenant_transaction(engine, company.tenant_id) as conn:
        access = qbo.access_token(
            conn, app.state.cipher, oauth_for(app, intuit), company.tenant_id, force_refresh=True
        )
    assert access is not None
