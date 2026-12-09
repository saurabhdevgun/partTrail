"""Keeping our copy current: webhooks, change data capture and the 15-minute job."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Iterator
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, text

from app import cli
from app.api.quickbooks import run_sync
from app.db.session import tenant_transaction
from app.quickbooks import importer, sync
from app.quickbooks.client import QboApiError
from tests.fake_intuit import FakeIntuit, fault

from .helpers import DB_URL, Company, SignedIn, owner_with_2fa
from .test_quickbooks import BASE, connect, intuit, oauth_for, outcome
from .test_quickbooks_import import RECORDS, item_line

__all__ = ["intuit"]

pytestmark = pytest.mark.db

VERIFIER = "test-verifier-token"
WEBHOOK = f"{BASE}/webhooks"


@pytest.fixture
def webhooks_on(app: FastAPI) -> Iterator[None]:
    previous = app.state.settings
    app.state.settings = previous.model_copy(update={"qbo_webhook_verifier": SecretStr(VERIFIER)})
    yield
    app.state.settings = previous


@pytest.fixture
def owner(app: FastAPI, company: Company, intuit: FakeIntuit) -> SignedIn:
    intuit.companies[intuit.realm]["records"] = deepcopy(RECORDS)
    signed_in = owner_with_2fa(company)
    assert outcome(connect(app, signed_in, intuit)) == {"connected": "1"}
    assert signed_in.client.post(f"{BASE}/import", headers=signed_in.headers).status_code == 202
    return signed_in


def sync_now(app: FastAPI, company: Company, intuit: FakeIntuit) -> sync.SyncResult:
    client = importer.open_client(
        company.engine, app.state.cipher, oauth_for(app, intuit), intuit.client(), company.tenant_id
    )
    return sync.sync_changes(company.engine, company.tenant_id, client)


def scalar(company: Company, sql: str) -> Any:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        return conn.execute(text(sql)).scalar()


def watermark(company: Company) -> datetime:
    value = scalar(
        company,
        "SELECT last_change_sync_at FROM sync_state WHERE entity = 'changes'",
    )
    assert isinstance(value, datetime)
    return value


def set_watermark(company: Company, moment: datetime) -> None:
    importer.set_watermark(company.engine, company.tenant_id, moment)


def signed(body: bytes) -> dict[str, str]:
    digest = hmac.new(VERIFIER.encode(), body, hashlib.sha256).digest()
    return {"intuit-signature": base64.b64encode(digest).decode()}


def main_site(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="https://parttrail.app")


# ---------------------------------------------------------------------------------------------
# Change sync
# ---------------------------------------------------------------------------------------------


def test_the_import_sets_the_starting_point(
    owner: SignedIn, company: Company, engine: Engine
) -> None:
    status = owner.client.get(f"{BASE}/import").json()
    synced = datetime.fromisoformat(status["synced_up_to"])
    assert datetime.now(UTC) - synced < timedelta(minutes=5)
    assert status["sync_error"] is None


def test_changes_are_applied(
    app: FastAPI, owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    before = watermark(company)
    realm = intuit.realm
    intuit.change(realm, "Customer", {"Id": "61", "DisplayName": "Northline Transport"})
    intuit.change(
        realm,
        "Item",
        {
            "Id": "11",
            "Name": "Brake chamber 30/30",
            "Sku": "BC-3030",
            "Type": "Inventory",
            "UnitPrice": 105,
        },
    )
    intuit.change(
        realm,
        "Invoice",
        {
            "Id": "205",
            "DocNumber": "INV-2050",
            "TxnDate": "2026-12-05",
            "CustomerRef": {"value": "61"},
            "TotalAmt": 90,
            "Line": [item_line("1", "11", 1, 90)],
        },
    )
    intuit.delete(realm, "Invoice", "190")
    intuit.delete(realm, "Customer", "58")  # merged away in QuickBooks

    result = sync_now(app, company, intuit)

    assert result.mode == "changes"
    assert result.rounds == 1
    assert {r.entity: (r.fetched, r.inserted, r.updated, r.removed) for r in result.results} == {
        "customers": (2, 1, 0, 1),
        "items": (1, 0, 1, 0),
        "invoices": (2, 1, 0, 1),
    }
    # The new invoice links to the customer created in the same sync.
    assert (
        scalar(
            company,
            "SELECT c.display_name FROM sales_documents d JOIN customers c ON c.id = d.customer_id "
            "WHERE d.doc_number = 'INV-2050'",
        )
        == "Northline Transport"
    )
    assert scalar(company, "SELECT unit_price FROM items WHERE qbo_id = '11'") == 105
    assert scalar(company, "SELECT count(*) FROM sales_documents WHERE qbo_id = '190'") == 0
    # Kept (old invoices point at it) but inactive.
    assert scalar(company, "SELECT active FROM customers WHERE qbo_id = '58'") is False
    # Asked QuickBooks with a few minutes' overlap, then moved the watermark forward.
    assert intuit.cdc_since[-1] <= before - sync.OVERLAP + timedelta(seconds=1)
    assert watermark(company) > before


def test_nothing_changed(
    app: FastAPI, owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    result = sync_now(app, company, intuit)
    assert result.mode == "changes"
    assert result.results == []
    assert len(intuit.cdc_since) == 1  # one QuickBooks call


def test_before_any_import_there_is_nothing_to_sync(
    app: FastAPI, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    owner = owner_with_2fa(company)
    assert outcome(connect(app, owner, intuit)) == {"connected": "1"}
    result = sync_now(app, company, intuit)
    assert result.mode == "not_imported"
    assert intuit.cdc_since == []


def test_too_old_for_quickbooks_change_history_runs_a_full_import(
    app: FastAPI, owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    set_watermark(company, datetime.now(UTC) - timedelta(days=31))
    result = sync_now(app, company, intuit)
    assert result.mode == "full"
    assert intuit.cdc_since == []
    assert len(result.results) == len(importer.EVERYTHING)
    assert datetime.now(UTC) - watermark(company) < timedelta(minutes=1)


def test_too_many_changes_runs_a_full_import(
    app: FastAPI,
    owner: SignedIn,
    company: Company,
    engine: Engine,
    intuit: FakeIntuit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync, "CDC_LIMIT", 2)
    intuit.change(intuit.realm, "Customer", {"Id": "61", "DisplayName": "A"})
    intuit.change(intuit.realm, "Customer", {"Id": "62", "DisplayName": "B"})
    result = sync_now(app, company, intuit)
    assert result.mode == "full"
    assert scalar(company, "SELECT count(*) FROM customers") == 4


@pytest.mark.parametrize(("pokes", "rounds"), [(1, 2), (10, sync.MAX_ROUNDS)])
def test_a_change_reported_mid_run_gets_another_round(
    app: FastAPI,
    owner: SignedIn,
    company: Company,
    engine: Engine,
    intuit: FakeIntuit,
    monkeypatch: pytest.MonkeyPatch,
    pokes: int,
    rounds: int,
) -> None:
    real_apply = importer.apply_changes
    calls: list[int] = []

    def apply_and_get_poked(*args: Any) -> list[importer.EntityResult]:
        calls.append(1)
        if len(calls) <= pokes:
            sync.request_sync(company.engine, company.tenant_id)  # a webhook arrives meanwhile
        return real_apply(*args)

    monkeypatch.setattr(importer, "apply_changes", apply_and_get_poked)
    assert sync_now(app, company, intuit).rounds == rounds


def test_a_quickbooks_error_is_shown_and_cleared(
    app: FastAPI, owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    intuit.api_script = [fault(400, "ValidationFault", "Try later", "2000")]
    with pytest.raises(QboApiError):
        sync_now(app, company, intuit)
    status = owner.client.get(f"{BASE}/import").json()
    assert status["sync_error"] == "QuickBooks error 400: Try later"

    sync_now(app, company, intuit)
    assert owner.client.get(f"{BASE}/import").json()["sync_error"] is None


def test_a_sync_waits_for_an_import(
    app: FastAPI, owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    with (
        importer.import_lock(company.engine, company.tenant_id),
        pytest.raises(importer.ImportBusy),
    ):
        sync_now(app, company, intuit)


def test_background_sync_never_raises(
    app: FastAPI, owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    oauth = oauth_for(app, intuit)
    with importer.import_lock(company.engine, company.tenant_id):
        run_sync(company.engine, company.tenant_id, app.state.cipher, oauth, intuit.client())
    owner.client.post(f"{BASE}/disconnect", headers=owner.headers)
    run_sync(company.engine, company.tenant_id, app.state.cipher, oauth, intuit.client())
    assert intuit.cdc_since == []


# ---------------------------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("webhooks_on")
@pytest.mark.parametrize("shape", ["cloudevents", "legacy"])
def test_webhook_triggers_a_sync(
    app: FastAPI, owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit, shape: str
) -> None:
    intuit.change(intuit.realm, "Customer", {"Id": "61", "DisplayName": "Northline Transport"})
    if shape == "cloudevents":
        payload: Any = [
            {
                "specversion": "1.0",
                "type": "qbo.customer.created.v1",
                "intuitaccountid": intuit.realm,
                "intuitentityid": "61",
            },
            {"type": "qbo.customer.created.v1", "intuitaccountid": "999999"},  # not ours
        ]
    else:
        payload = {"eventNotifications": [{"realmId": intuit.realm, "dataChangeEvent": {}}]}
    body = json.dumps(payload).encode()

    r = main_site(app).post(WEBHOOK, content=body, headers=signed(body))

    assert r.status_code == 200, r.text
    assert r.json() == {"companies": 1}
    assert scalar(company, "SELECT count(*) FROM customers WHERE qbo_id = '61'") == 1


@pytest.mark.usefixtures("webhooks_on")
def test_webhook_with_a_bad_signature_is_refused(app: FastAPI, intuit: FakeIntuit) -> None:
    body = json.dumps([{"intuitaccountid": intuit.realm}]).encode()
    r = main_site(app).post(WEBHOOK, content=body, headers={"intuit-signature": "nope"})
    assert r.status_code == 401
    r = main_site(app).post(WEBHOOK, content=body)
    assert r.status_code == 401


@pytest.mark.usefixtures("webhooks_on")
def test_webhook_size_limit(app: FastAPI) -> None:
    body = b" " * 1_000_001
    assert main_site(app).post(WEBHOOK, content=body, headers=signed(body)).status_code == 413


@pytest.mark.usefixtures("webhooks_on")
def test_unreadable_webhook_is_acknowledged(app: FastAPI) -> None:
    body = b"not json"
    r = main_site(app).post(WEBHOOK, content=body, headers=signed(body))
    assert r.status_code == 200
    assert r.json() == {"companies": 0}


def test_webhooks_off_without_a_verifier_token(app: FastAPI) -> None:
    body = b"[]"
    assert main_site(app).post(WEBHOOK, content=body, headers=signed(body)).status_code == 503


# ---------------------------------------------------------------------------------------------
# The 15-minute job
# ---------------------------------------------------------------------------------------------


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, intuit: FakeIntuit) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    monkeypatch.setenv("PARTTRAIL_QBO_CLIENT_ID", "test-client")
    monkeypatch.setenv("PARTTRAIL_QBO_CLIENT_SECRET", "test-secret")
    monkeypatch.setattr(cli, "make_http", intuit.client)


@pytest.mark.usefixtures("cli_env")
def test_job_syncs_connected_companies(
    owner: SignedIn,
    company: Company,
    engine: Engine,
    intuit: FakeIntuit,
    capsys: pytest.CaptureFixture[str],
) -> None:
    intuit.change(intuit.realm, "Vendor", {"Id": "6", "DisplayName": "Northern Axle Co."})
    assert cli.main(["sync-changes", "--slug", company.slug]) == 0
    assert f"{company.slug}: changes, 1 records." in capsys.readouterr().out
    assert scalar(company, "SELECT count(*) FROM vendors") == 2


@pytest.mark.usefixtures("cli_env")
def test_job_reports_failures_and_busy_companies(
    owner: SignedIn,
    company: Company,
    engine: Engine,
    intuit: FakeIntuit,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with importer.import_lock(company.engine, company.tenant_id):
        assert cli.main(["sync-changes", "--slug", company.slug]) == 0
    assert "skipped" in capsys.readouterr().out

    intuit.api_script = [fault(400, "ValidationFault", "Nope", "2000")]
    assert cli.main(["sync-changes", "--slug", company.slug]) == 1
    assert f"{company.slug}: failed (QboApiError)." in capsys.readouterr().out


def test_job_needs_quickbooks_keys(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    monkeypatch.delenv("PARTTRAIL_QBO_CLIENT_ID", raising=False)
    assert cli.main(["sync-changes"]) == 1
    assert "keys are not set" in capsys.readouterr().out


def test_job_checks_each_company_is_connected(owner: SignedIn, company: Company) -> None:
    assert cli.connected(company.engine, company.tenant_id) is True
    owner.client.post(f"{BASE}/disconnect", headers=owner.headers)
    assert cli.connected(company.engine, company.tenant_id) is False


@pytest.mark.usefixtures("cli_env")
def test_job_skips_companies_without_quickbooks(
    company: Company, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["sync-changes", "--slug", company.slug]) == 0
    assert capsys.readouterr().out == ""


def test_job_http_client_never_follows_redirects() -> None:
    with cli.make_http() as http:
        assert http.follow_redirects is False


# ---------------------------------------------------------------------------------------------
# Sync now (Settings)
# ---------------------------------------------------------------------------------------------


def test_sync_now_fetches_changes_at_once(
    owner: SignedIn, company: Company, intuit: FakeIntuit
) -> None:
    intuit.change(intuit.realm, "Vendor", {"Id": "6", "DisplayName": "Northern Axle Co."})
    r = owner.client.post(f"{BASE}/sync", headers=owner.headers)
    assert r.status_code == 202 and r.json() == {"started": True}
    assert scalar(company, "SELECT count(*) FROM vendors") == 2  # ran after the answer


def test_sync_now_needs_quickbooks_and_the_owner(
    app: FastAPI, owner: SignedIn, company: Company
) -> None:
    owner.client.post(f"{BASE}/disconnect", headers=owner.headers)
    assert owner.client.post(f"{BASE}/sync", headers=owner.headers).status_code == 409
