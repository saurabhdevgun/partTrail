"""Importing customers, vendors and parts: Intuit is faked, the database is real."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from app.core.keyring import TenantCipher
from app.db.session import tenant_transaction
from app.quickbooks import connection as qbo
from app.quickbooks import importer
from app.quickbooks.client import QboClient, RateLimiter
from tests.fake_intuit import FakeIntuit, fault

from .conftest import SeededTenant
from .helpers import Company, SignedIn, invite_and_join, login_ok, owner_with_2fa
from .test_quickbooks import BASE, connect, intuit, oauth_for, outcome

__all__ = ["intuit"]  # the fixture, re-used from the connection tests

pytestmark = pytest.mark.db

IMPORT = f"{BASE}/import"


def records() -> dict[str, list[Any]]:
    return {
        "Customer": [
            {
                "Id": "58",
                "SyncToken": "3",
                "DisplayName": "Ridgeway Haulage",
                "PrimaryEmailAddr": {"Address": "ap@ridgewayhaul.ca"},
                "BillAddr": {"City": "Mississauga", "CountrySubDivisionCode": "ON"},
                "Balance": 6120,
                "Active": True,
            },
            {"Id": "59", "DisplayName": "Old Fleet Co", "Active": False},
            {"Id": "60"},  # no name: skipped
            "not a record",  # skipped
        ],
        "Vendor": [{"Id": "5", "DisplayName": "Fleetline Supply", "Balance": "2150.00"}],
        "Item": [
            {
                "Id": "11",
                "Name": "Brake chamber 30/30",
                "Sku": "bc 3030",
                "Type": "Inventory",
                "UnitPrice": 100,
                "QtyOnHand": 2,
            },
            {"Id": "12", "Name": "AD-9", "Type": "Inventory", "Active": False},
            {"Id": "13", "Name": "Brakes", "Type": "Category"},  # skipped
        ],
    }


@pytest.fixture
def owner(app: FastAPI, company: Company, intuit: FakeIntuit) -> SignedIn:
    intuit.companies[intuit.realm]["records"] = records()
    signed_in = owner_with_2fa(company)
    assert outcome(connect(app, signed_in, intuit)) == {"connected": "1"}
    return signed_in


def run(owner: SignedIn) -> httpx.Response:
    return owner.client.post(IMPORT, headers=owner.headers)


def by_entity(response: httpx.Response) -> dict[str, dict[str, int]]:
    assert response.status_code == 200, response.text
    return {r.pop("entity"): r for r in response.json()["results"]}


def scalar(engine: Engine, company: Company, sql: str) -> Any:
    with tenant_transaction(engine, company.tenant_id) as conn:
        return conn.execute(text(sql)).scalar()


# ---------------------------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------------------------


def test_owner_imports_customers_vendors_and_parts(
    owner: SignedIn, company: Company, engine: Engine
) -> None:
    response = run(owner)
    results = by_entity(response)

    assert results == {
        "customers": {"fetched": 4, "inserted": 2, "updated": 0, "skipped": 2},
        "vendors": {"fetched": 1, "inserted": 1, "updated": 0, "skipped": 0},
        "items": {"fetched": 3, "inserted": 2, "updated": 0, "skipped": 1},
    }
    assert response.json()["quickbooks_calls"] == 3
    with tenant_transaction(engine, company.tenant_id) as conn:
        ridgeway = conn.execute(
            text(
                "SELECT display_name, email, billing_city, balance, active FROM customers "
                "WHERE qbo_id = '58'"
            )
        ).one()
        assert tuple(ridgeway) == (
            "Ridgeway Haulage",
            "ap@ridgewayhaul.ca",
            "Mississauga",
            6120,
            True,
        )
        assert (
            conn.execute(text("SELECT active FROM customers WHERE qbo_id = '59'")).scalar() is False
        )
        part = conn.execute(
            text("SELECT part_number, part_number_norm, type FROM items WHERE qbo_id = '11'")
        ).one()
        assert tuple(part) == ("bc 3030", "BC3030", "inventory")


def test_status_shows_what_was_imported(owner: SignedIn) -> None:
    assert owner.client.get(IMPORT).json() == []
    run(owner)
    status = {s["entity"]: s for s in owner.client.get(IMPORT).json()}
    assert status["customers"]["record_count"] == 2
    assert status["items"]["record_count"] == 2
    assert status["vendors"]["last_error"] is None
    assert status["vendors"]["last_full_import_at"] is not None


def test_running_again_updates_instead_of_duplicating(
    owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    run(owner)
    customers = intuit.companies[intuit.realm]["records"]["Customer"]
    customers[0] = {**customers[0], "DisplayName": "Ridgeway Haulage Ltd", "SyncToken": "4"}

    results = by_entity(run(owner))

    assert results["customers"] == {"fetched": 4, "inserted": 0, "updated": 2, "skipped": 2}
    assert scalar(engine, company, "SELECT count(*) FROM customers") == 2
    assert scalar(engine, company, "SELECT display_name FROM customers WHERE qbo_id = '58'") == (
        "Ridgeway Haulage Ltd"
    )


def test_import_is_audited(owner: SignedIn, company: Company, engine: Engine) -> None:
    run(owner)
    details = scalar(
        engine,
        company,
        "SELECT details FROM audit_log WHERE action = 'quickbooks_imported' ORDER BY seq DESC",
    )
    assert details["items"] == {"inserted": 2, "updated": 0, "skipped": 1}


def test_other_companies_never_see_the_rows(
    owner: SignedIn, company: Company, engine: Engine, tenant_b: SeededTenant
) -> None:
    run(owner)
    with tenant_transaction(engine, tenant_b.id) as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM customers WHERE qbo_id = '58'")).scalar() == 0
        )


@pytest.mark.parametrize("count", [7, 6])  # a part-filled last batch, and an exact fit
def test_large_imports_are_written_in_batches(
    owner: SignedIn,
    company: Company,
    engine: Engine,
    intuit: FakeIntuit,
    app: FastAPI,
    count: int,
) -> None:
    intuit.companies[intuit.realm]["records"]["Item"] = [
        {"Id": str(i), "Name": f"P-{i}", "Type": "Inventory"} for i in range(1, count + 1)
    ]
    cipher: TenantCipher = app.state.cipher
    client = importer.open_client(
        engine, cipher, oauth_for(app, intuit), intuit.client(), company.tenant_id
    )
    items = importer.MASTER_DATA[2]
    results = importer.import_master_data(
        engine, company.tenant_id, client, entities=(items,), batch_size=3
    )
    assert results == [importer.EntityResult("items", count, count, 0, 0)]
    assert scalar(engine, company, "SELECT count(*) FROM items") == count


# ---------------------------------------------------------------------------------------------
# Who may import
# ---------------------------------------------------------------------------------------------


def test_only_the_owner_can_import(app: FastAPI, owner: SignedIn, company: Company) -> None:
    sales = invite_and_join(app, owner, company.slug, f"sales@{company.slug}.example.com", "sales")
    headers = login_ok(sales, f"sales@{company.slug}.example.com")
    assert sales.post(IMPORT, headers=headers).status_code == 403
    assert sales.get(IMPORT).status_code == 200  # anyone signed in can see the status


def test_import_needs_csrf(owner: SignedIn) -> None:
    assert owner.client.post(IMPORT).status_code == 403


# ---------------------------------------------------------------------------------------------
# When things go wrong
# ---------------------------------------------------------------------------------------------


def test_not_connected(app: FastAPI, company: Company, intuit: FakeIntuit) -> None:
    owner = owner_with_2fa(company)
    r = run(owner)
    assert r.status_code == 409
    assert r.json()["detail"] == "Connect QuickBooks first."


def test_needs_reconnect(owner: SignedIn, company: Company, engine: Engine) -> None:
    with tenant_transaction(engine, company.tenant_id) as conn:
        conn.execute(text("UPDATE qbo_connections SET status = 'needs_reauth'"))
    r = run(owner)
    assert r.status_code == 409
    assert "connected again" in r.json()["detail"]


def expire_access_token(engine: Engine, company: Company) -> None:
    with tenant_transaction(engine, company.tenant_id) as conn:
        conn.execute(
            text("UPDATE qbo_connections SET access_token_expires_at = now() - interval '1 hour'")
        )


def test_intuit_revoked_us(
    owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    expire_access_token(engine, company)
    intuit.refresh_tokens.clear()  # Intuit no longer knows our refresh token
    r = run(owner)
    assert r.status_code == 409
    assert owner.client.get(BASE).json()["status"] == "needs_reauth"


def test_intuit_sign_in_down(
    owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    expire_access_token(engine, company)
    intuit.token_endpoint_down = True
    assert run(owner).status_code == 503


def test_quickbooks_error_part_way(
    owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    # Customers import fine; QuickBooks refuses the vendor query.
    customers_page = httpx.Response(
        200, json={"QueryResponse": {"Customer": records()["Customer"]}}
    )
    intuit.api_script = [
        customers_page,
        fault(400, "ValidationFault", "Something odd", "2010"),
    ]
    r = run(owner)

    assert r.status_code == 502
    assert "What was copied is kept" in r.json()["detail"]
    status = {s["entity"]: s for s in owner.client.get(IMPORT).json()}
    assert status["customers"]["record_count"] == 2
    assert status["vendors"]["last_error"] == "QuickBooks error 400: Something odd"
    assert status["vendors"]["record_count"] is None
    assert (
        scalar(
            engine,
            company,
            "SELECT count(*) FROM audit_log WHERE action = 'quickbooks_import_failed'",
        )
        == 1
    )

    # Running again succeeds and clears the error.
    assert run(owner).status_code == 200
    status = {s["entity"]: s for s in owner.client.get(IMPORT).json()}
    assert status["vendors"]["last_error"] is None
    assert status["vendors"]["record_count"] == 1


def test_one_import_at_a_time(owner: SignedIn, company: Company, engine: Engine) -> None:
    with importer.import_lock(engine, company.tenant_id):
        r = run(owner)
    assert r.status_code == 409
    assert "already running" in r.json()["detail"]
    assert run(owner).status_code == 200  # the lock was released


def test_unexpected_failure_is_recorded(company: Company, engine: Engine) -> None:
    def broken(_force: bool) -> str:
        raise qbo.NeedsReconnect

    with httpx.Client() as http:
        client = QboClient(http, "sandbox", "1", broken, limiter=RateLimiter(per_minute=10**6))
        with pytest.raises(qbo.NeedsReconnect):
            importer.import_master_data(engine, company.tenant_id, client)
    with tenant_transaction(engine, company.tenant_id) as conn:
        error = conn.execute(
            text("SELECT last_error FROM sync_state WHERE entity = 'customers'")
        ).scalar()
    assert error == "QuickBooks needs to be connected again."


def test_other_failures_are_described_plainly() -> None:
    assert importer._describe(ValueError("secret detail")) == "Import stopped (ValueError)."
