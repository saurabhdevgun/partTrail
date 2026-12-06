"""Deleting data copied from QuickBooks after a disconnect (Intuit's data-usage rules)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from app.cli import main as cli_main
from app.db.session import tenant_transaction
from app.quickbooks import connection as qbo
from app.quickbooks import importer, retention
from tests.fake_intuit import FakeIntuit

from .helpers import DB_URL, Company, SignedIn, owner_with_2fa
from .test_quickbooks import BASE, connect, intuit, oauth_for, outcome
from .test_quickbooks_import import RECORDS

__all__ = ["intuit"]

pytestmark = pytest.mark.db

DELETE = f"{BASE}/delete-data"
COPIED = ("customers", "vendors", "items", "sales_documents", "sales_lines", "payments")


@pytest.fixture
def owner(app: FastAPI, company: Company, intuit: FakeIntuit) -> SignedIn:
    intuit.companies[intuit.realm]["records"] = {k: list(v) for k, v in RECORDS.items()}
    signed_in = owner_with_2fa(company)
    assert outcome(connect(app, signed_in, intuit)) == {"connected": "1"}
    assert signed_in.client.post(f"{BASE}/import", headers=signed_in.headers).status_code == 202
    return signed_in


def counts(engine: Engine, company: Company) -> dict[str, Any]:
    with tenant_transaction(engine, company.tenant_id) as conn:
        return {
            t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar()  # noqa: S608
            for t in (*COPIED, "qbo_connections")
        }


def disconnect(owner: SignedIn) -> None:
    assert owner.client.post(f"{BASE}/disconnect", headers=owner.headers).status_code == 204


def age_disconnect(engine: Engine, company: Company, days: int) -> None:
    with tenant_transaction(engine, company.tenant_id) as conn:
        conn.execute(
            text("UPDATE qbo_connections SET disconnected_at = now() - make_interval(days => :d)"),
            {"d": days},
        )


def test_disconnecting_keeps_the_data_for_30_days(
    owner: SignedIn, company: Company, engine: Engine
) -> None:
    assert owner.client.get(BASE).json()["data_deleted_after"] is None
    disconnect(owner)

    status = owner.client.get(BASE).json()
    deleted_after = datetime.fromisoformat(status["data_deleted_after"])
    expected = datetime.now(UTC) + timedelta(days=30)
    assert abs(deleted_after - expected) < timedelta(minutes=5)
    assert counts(engine, company)["customers"] == 2  # still there

    disconnect(owner)  # disconnecting twice doesn't restart the clock
    assert owner.client.get(BASE).json()["data_deleted_after"] == status["data_deleted_after"]


def test_reconnecting_stops_the_clock(app: FastAPI, owner: SignedIn, intuit: FakeIntuit) -> None:
    disconnect(owner)
    assert outcome(connect(app, owner, intuit)) == {"connected": "1"}
    status = owner.client.get(BASE).json()
    assert status["status"] == "connected"
    assert status["data_deleted_after"] is None


def test_losing_access_at_intuit_also_starts_the_clock(
    app: FastAPI, owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    with tenant_transaction(engine, company.tenant_id) as conn:
        conn.execute(text("UPDATE qbo_connections SET access_token_expires_at = now()"))
    intuit.refresh_tokens.clear()
    with tenant_transaction(engine, company.tenant_id) as conn:
        assert (
            qbo.access_token(conn, app.state.cipher, oauth_for(app, intuit), company.tenant_id)
            is None
        )
    status = owner.client.get(BASE).json()
    assert status["status"] == "needs_reauth"
    assert status["data_deleted_after"] is not None


# ---------------------------------------------------------------------------------------------
# Deleting straight away
# ---------------------------------------------------------------------------------------------


def test_owner_can_delete_the_data_now(owner: SignedIn, company: Company, engine: Engine) -> None:
    disconnect(owner)
    r = owner.client.post(DELETE, json={"confirm": company.slug.upper()}, headers=owner.headers)
    assert r.status_code == 200, r.text
    assert r.json()["customers"] == 2
    assert r.json()["sales_lines"] > 0

    assert set(counts(engine, company).values()) == {0}
    status = owner.client.get(BASE).json()
    assert status["status"] == "disconnected"
    assert status["data_deleted_after"] is None
    with tenant_transaction(engine, company.tenant_id) as conn:
        details = conn.execute(
            text("SELECT details FROM audit_log WHERE action = 'quickbooks_data_deleted'")
        ).scalar_one()
    assert details["reason"] == "owner_request"
    assert owner.client.get(f"{BASE}/import").json() == {
        "running": False,
        "synced_up_to": None,
        "sync_error": None,
        "entities": [],
    }


def test_deleting_needs_the_company_address_typed(owner: SignedIn) -> None:
    disconnect(owner)
    r = owner.client.post(DELETE, json={"confirm": "yes"}, headers=owner.headers)
    assert r.status_code == 422


def test_deleting_needs_a_disconnect_first(owner: SignedIn, company: Company) -> None:
    r = owner.client.post(DELETE, json={"confirm": company.slug}, headers=owner.headers)
    assert r.status_code == 409
    assert r.json()["detail"] == "Disconnect QuickBooks first."


def test_deleting_waits_for_a_running_import(
    owner: SignedIn, company: Company, engine: Engine
) -> None:
    disconnect(owner)
    with importer.import_lock(engine, company.tenant_id):
        r = owner.client.post(DELETE, json={"confirm": company.slug}, headers=owner.headers)
    assert r.status_code == 409
    assert counts(engine, company)["customers"] == 2


# ---------------------------------------------------------------------------------------------
# The daily job
# ---------------------------------------------------------------------------------------------


def test_daily_job_deletes_only_after_30_days(
    owner: SignedIn,
    company: Company,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    disconnect(owner)
    age_disconnect(engine, company, 29)
    assert company.slug not in [slug for _, slug in retention.due_for_purge(engine)]

    age_disconnect(engine, company, 31)
    assert cli_main(["purge-disconnected"]) == 0
    assert f"{company.slug}: deleted" in capsys.readouterr().out
    assert set(counts(engine, company).values()) == {0}
    with tenant_transaction(engine, company.tenant_id) as conn:
        details = conn.execute(
            text("SELECT details FROM audit_log WHERE action = 'quickbooks_data_deleted'")
        ).scalar_one()
    assert details["reason"] == "retention_period_ended"

    assert cli_main(["purge-disconnected"]) == 0
    assert "Nothing to delete." in capsys.readouterr().out


def test_connected_companies_are_never_purged(
    owner: SignedIn, company: Company, engine: Engine
) -> None:
    age_disconnect(engine, company, 90)  # a stray timestamp while still connected
    assert company.slug not in [slug for _, slug in retention.due_for_purge(engine)]


# ---------------------------------------------------------------------------------------------
# The encrypted realmId survives a key rotation
# ---------------------------------------------------------------------------------------------


def test_realm_id_is_resealed_on_key_rotation(
    app: FastAPI,
    owner: SignedIn,
    company: Company,
    engine: Engine,
    intuit: FakeIntuit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    assert cli_main(["rotate-key", "--slug", company.slug]) == 0
    with tenant_transaction(engine, company.tenant_id) as conn:
        sealed = bytes(conn.execute(text("SELECT realm_id_enc FROM qbo_connections")).scalar_one())
        assert int.from_bytes(sealed[1:5], "big") == 2
        access = qbo.access_token(conn, app.state.cipher, oauth_for(app, intuit), company.tenant_id)
    assert access is not None and access.realm_id == intuit.realm
