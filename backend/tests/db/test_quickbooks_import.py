"""The full QuickBooks import: Intuit is faked, the database is real."""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from app.api.quickbooks import run_import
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
ALL_KEYS = list(importer.ENTITY_KEYS)


def item_line(line_id: str, item: str, qty: int, price: int) -> dict[str, Any]:
    return {
        "Id": line_id,
        "DetailType": "SalesItemLineDetail",
        "Amount": qty * price,
        "SalesItemLineDetail": {"ItemRef": {"value": item}, "Qty": qty, "UnitPrice": price},
    }


RECORDS: dict[str, list[Any]] = {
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
    "Invoice": [
        {
            "Id": "204",
            "DocNumber": "INV-2041",
            "TxnDate": "2026-11-28",
            "DueDate": "2026-12-28",
            "CustomerRef": {"value": "58"},
            "TotalAmt": 1240,
            "Balance": 1240,
            "CurrencyRef": {"value": "CAD"},
            "Line": [
                item_line("1", "11", 2, 85),
                item_line("2", "999", 1, 40),  # a part we never imported: kept, unlinked
                {"Id": "3", "DetailType": "DiscountLineDetail", "Amount": 10},
            ],
        },
        {
            "Id": "190",
            "DocNumber": "INV-1902",
            "TxnDate": "2026-07-21",
            "CustomerRef": {"value": "58"},
            "TotalAmt": 92,
            "Line": [item_line("1", "11", 1, 92)],
        },
    ],
    "SalesReceipt": [{"Id": "1033", "TxnDate": "2026-10-21", "TotalAmt": 100, "Line": []}],
    "Bill": [
        {
            "Id": "77",
            "TxnDate": "2026-11-18",
            "DueDate": "2026-12-03",
            "VendorRef": {"value": "5", "name": "Fleetline Supply"},
            "TotalAmt": 650,
            "Balance": 650,
            "Line": [
                {
                    "Id": "1",
                    "DetailType": "ItemBasedExpenseLineDetail",
                    "Amount": 620,
                    "ItemBasedExpenseLineDetail": {
                        "ItemRef": {"value": "11"},
                        "Qty": 10,
                        "UnitPrice": 62,
                    },
                },
                {
                    "Id": "2",
                    "DetailType": "AccountBasedExpenseLineDetail",
                    "Amount": 30,
                    "AccountBasedExpenseLineDetail": {"AccountRef": {"name": "Freight"}},
                },
            ],
        }
    ],
    "Purchase": [
        {
            "Id": "88",
            "TxnDate": "2026-12-04",
            "EntityRef": {"value": "5", "type": "Vendor", "name": "Fleetline Supply"},
            "PaymentType": "CreditCard",
            "TotalAmt": 269.62,
        }
    ],
    "Payment": [
        {"Id": "300", "TxnDate": "2026-12-01", "CustomerRef": {"value": "58"}, "TotalAmt": 610}
    ],
    "BillPayment": [
        {
            "Id": "400",
            "TxnDate": "2026-12-02",
            "VendorRef": {"value": "5"},
            "PayType": "Check",
            "TotalAmt": 2150,
        }
    ],
}


@pytest.fixture
def owner(app: FastAPI, company: Company, intuit: FakeIntuit) -> SignedIn:
    intuit.companies[intuit.realm]["records"] = deepcopy(RECORDS)
    signed_in = owner_with_2fa(company)
    assert outcome(connect(app, signed_in, intuit)) == {"connected": "1"}
    return signed_in


def run(owner: SignedIn) -> httpx.Response:
    # The import runs as a background task; the test client waits for it to finish.
    return owner.client.post(IMPORT, headers=owner.headers)


def status_of(owner: SignedIn) -> dict[str, Any]:
    body = owner.client.get(IMPORT).json()
    return {"running": body["running"], **{e["entity"]: e for e in body["entities"]}}


def query(engine: Engine, company: Company, sql: str, **params: Any) -> list[Any]:
    with tenant_transaction(engine, company.tenant_id) as conn:
        return [tuple(r) for r in conn.execute(text(sql), params).all()]


def scalar(engine: Engine, company: Company, sql: str) -> Any:
    with tenant_transaction(engine, company.tenant_id) as conn:
        return conn.execute(text(sql)).scalar()


def last_audit(engine: Engine, company: Company, action: str) -> Any:
    with tenant_transaction(engine, company.tenant_id) as conn:
        return conn.execute(
            text("SELECT details FROM audit_log WHERE action = :a ORDER BY seq DESC LIMIT 1"),
            {"a": action},
        ).scalar()


# ---------------------------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------------------------


def test_owner_imports_everything(owner: SignedIn, company: Company, engine: Engine) -> None:
    assert status_of(owner) == {"running": False}
    response = run(owner)
    assert response.status_code == 202, response.text
    assert response.json() == {"started": True}

    details = last_audit(engine, company, "quickbooks_imported")
    assert details["quickbooks_calls"] == len(ALL_KEYS)
    assert details["customers"] == {"inserted": 2, "updated": 0, "skipped": 2, "removed": 0}
    assert details["items"] == {"inserted": 2, "updated": 0, "skipped": 1, "removed": 0}
    assert details["invoices"]["inserted"] == 2
    assert details["credit_memos"] == {"inserted": 0, "updated": 0, "skipped": 0, "removed": 0}

    status = status_of(owner)
    assert status.pop("running") is False
    assert list(status) == ALL_KEYS
    assert status["customers"]["record_count"] == 2
    assert status["bill_payments"]["record_count"] == 1
    assert all(s["last_error"] is None and s["last_full_import_at"] for s in status.values())


def test_names_and_parts(owner: SignedIn, company: Company, engine: Engine) -> None:
    run(owner)
    assert query(
        engine,
        company,
        "SELECT qbo_id, display_name, email, billing_city, balance, active "
        "FROM customers ORDER BY qbo_id",
    ) == [
        ("58", "Ridgeway Haulage", "ap@ridgewayhaul.ca", "Mississauga", Decimal("6120.00"), True),
        ("59", "Old Fleet Co", None, None, Decimal("0.00"), False),
    ]
    assert query(
        engine, company, "SELECT part_number, part_number_norm FROM items WHERE qbo_id = '11'"
    ) == [("bc 3030", "BC3030")]


def test_invoices_link_to_customers_and_parts(
    owner: SignedIn, company: Company, engine: Engine
) -> None:
    run(owner)
    lines = query(
        engine,
        company,
        "SELECT l.line_num, i.qbo_id, l.qty, l.unit_price, l.amount FROM sales_lines l "
        "JOIN sales_documents d ON d.id = l.document_id LEFT JOIN items i ON i.id = l.item_id "
        "WHERE d.doc_number = 'INV-2041' ORDER BY l.line_num",
    )
    assert lines == [
        (1, "11", Decimal("2.0000"), Decimal("85.0000"), Decimal("170.00")),
        (2, None, Decimal("1.0000"), Decimal("40.0000"), Decimal("40.00")),
        (3, None, None, None, Decimal("-10.00")),
    ]
    # The special-price history works straight away.
    assert query(
        engine,
        company,
        "SELECT customer_name, part_number, last_price, list_price, last_sold_on "
        "FROM v_last_customer_price",
    ) == [
        ("Ridgeway Haulage", "bc 3030", Decimal("85.0000"), Decimal("100.0000"), date(2026, 11, 28))
    ]


def test_purchases_and_payments(owner: SignedIn, company: Company, engine: Engine) -> None:
    run(owner)
    assert query(
        engine,
        company,
        "SELECT d.doc_type::text, v.display_name, d.payment_method, d.total, d.balance, "
        "d.currency FROM purchase_documents d LEFT JOIN vendors v ON v.id = d.vendor_id "
        "ORDER BY d.doc_type",
    ) == [
        ("bill", "Fleetline Supply", None, Decimal("650.00"), Decimal("650.00"), "CAD"),
        # No currency from QuickBooks: the company's home currency is used.
        ("expense", "Fleetline Supply", "credit_card", Decimal("269.62"), Decimal("0.00"), "CAD"),
    ]
    assert query(
        engine,
        company,
        "SELECT l.account_name, l.unit_cost FROM purchase_lines l ORDER BY l.line_num",
    ) == [(None, Decimal("62.0000")), ("Freight", None)]
    assert query(
        engine,
        company,
        "SELECT p.payment_type::text, c.display_name, v.display_name, p.payment_method, p.total "
        "FROM payments p LEFT JOIN customers c ON c.id = p.customer_id "
        "LEFT JOIN vendors v ON v.id = p.vendor_id ORDER BY p.payment_type",
    ) == [
        ("customer_payment", "Ridgeway Haulage", None, None, Decimal("610.00")),
        ("bill_payment", None, "Fleetline Supply", "cheque", Decimal("2150.00")),
    ]


def test_names_include_inactive_but_transactions_ask_plainly(
    owner: SignedIn, intuit: FakeIntuit
) -> None:
    run(owner)
    queries = [r.url.params["query"] for r in intuit.requests if "query" in r.url.params]
    customers = next(q for q in queries if "FROM Customer" in q)
    assert "SELECT * FROM Customer WHERE Active IN (true, false)" in customers
    assert "WHERE" not in next(q for q in queries if "FROM Invoice" in q)


def test_running_again_updates_and_removes_deleted_transactions(
    owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    run(owner)
    records = intuit.companies[intuit.realm]["records"]
    records["Customer"][0]["DisplayName"] = "Ridgeway Haulage Ltd"
    invoice = records["Invoice"][0]
    invoice["Line"] = [item_line("1", "11", 3, 80)]  # the invoice was edited
    records["Invoice"][1]["TxnDate"] = "garbled"  # unreadable now: skipped, but kept
    records["Invoice"].append({"TxnDate": "2026-12-01"})  # no id: skipped
    records["SalesReceipt"] = []  # deleted in QuickBooks... but an empty answer is not trusted
    records["Payment"] = [{"Id": "301", "TxnDate": "2026-12-03", "TotalAmt": 5}]  # 300 deleted

    run(owner)

    details = last_audit(engine, company, "quickbooks_imported")
    assert details["customers"] == {"inserted": 0, "updated": 2, "skipped": 2, "removed": 0}
    assert details["invoices"] == {"inserted": 0, "updated": 1, "skipped": 2, "removed": 0}
    assert details["sales_receipts"]["removed"] == 0
    assert details["customer_payments"] == {
        "inserted": 1,
        "updated": 0,
        "skipped": 0,
        "removed": 1,
    }
    assert scalar(engine, company, "SELECT count(*) FROM customers") == 2
    assert scalar(engine, company, "SELECT display_name FROM customers WHERE qbo_id = '58'") == (
        "Ridgeway Haulage Ltd"
    )
    assert query(
        engine,
        company,
        "SELECT l.qty, l.unit_price FROM sales_lines l JOIN sales_documents d "
        "ON d.id = l.document_id WHERE d.qbo_id = '204'",
    ) == [(Decimal("3.0000"), Decimal("80.0000"))]
    assert scalar(engine, company, "SELECT count(*) FROM sales_documents WHERE qbo_id = '190'") == 1
    assert (
        scalar(engine, company, "SELECT count(*) FROM sales_documents WHERE qbo_id = '1033'") == 1
    )
    assert query(
        engine, company, "SELECT qbo_id FROM payments WHERE payment_type = 'customer_payment'"
    ) == [("301",)]


def test_other_companies_never_see_the_rows(
    owner: SignedIn, engine: Engine, tenant_b: SeededTenant
) -> None:
    run(owner)
    with tenant_transaction(engine, tenant_b.id) as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM sales_documents WHERE qbo_id = '204'")).scalar()
            == 0
        )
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
    intuit.companies[intuit.realm]["records"]["Invoice"] = [
        {"Id": str(i), "TxnDate": "2026-12-01", "Line": [item_line("1", "11", 1, 9)]}
        for i in range(1, count + 1)
    ]
    cipher: TenantCipher = app.state.cipher
    client = importer.open_client(
        engine, cipher, oauth_for(app, intuit), intuit.client(), company.tenant_id
    )
    entities = (importer.MASTER_DATA[2], importer.TRANSACTIONS[0])  # parts, then invoices
    results = importer.import_all(
        engine, company.tenant_id, client, entities=entities, batch_size=3
    )
    assert results[1] == importer.EntityResult("invoices", count, count, 0, 0, 0)
    assert scalar(engine, company, "SELECT count(*) FROM sales_lines") == count


# ---------------------------------------------------------------------------------------------
# Who may import
# ---------------------------------------------------------------------------------------------


def test_only_the_owner_can_import(app: FastAPI, owner: SignedIn, company: Company) -> None:
    email = f"sales@{company.slug}.example.com"
    sales = invite_and_join(app, owner, company.slug, email, "sales")
    headers = login_ok(sales, email)
    assert sales.post(IMPORT, headers=headers).status_code == 403
    assert sales.get(IMPORT).status_code == 200  # anyone signed in can see the status


def test_import_needs_csrf(owner: SignedIn) -> None:
    assert owner.client.post(IMPORT).status_code == 403


# ---------------------------------------------------------------------------------------------
# When things go wrong
# ---------------------------------------------------------------------------------------------


def test_not_connected(company: Company, intuit: FakeIntuit) -> None:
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
    assert run(owner).status_code == 409
    assert owner.client.get(BASE).json()["status"] == "needs_reauth"


def test_intuit_sign_in_down(
    owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    expire_access_token(engine, company)
    intuit.token_endpoint_down = True
    assert run(owner).status_code == 503


def test_one_import_at_a_time(owner: SignedIn, company: Company, engine: Engine) -> None:
    with importer.import_lock(engine, company.tenant_id):
        assert status_of(owner)["running"] is True
        r = run(owner)
    assert r.status_code == 409
    assert "already running" in r.json()["detail"]
    assert status_of(owner)["running"] is False
    assert run(owner).status_code == 202  # the lock was released


def test_quickbooks_error_part_way(
    owner: SignedIn, company: Company, engine: Engine, intuit: FakeIntuit
) -> None:
    # Customers import fine; QuickBooks refuses the vendor query.
    intuit.api_script = [
        httpx.Response(200, json={"QueryResponse": {"Customer": RECORDS["Customer"]}}),
        fault(400, "ValidationFault", "Something odd", "2010"),
    ]
    assert run(owner).status_code == 202

    status = status_of(owner)
    assert status["customers"]["record_count"] == 2
    assert status["vendors"]["last_error"] == "QuickBooks error 400: Something odd"
    assert status["vendors"]["record_count"] is None
    assert "items" not in status
    assert last_audit(engine, company, "quickbooks_import_failed") == {
        "error": "QboApiError",
        "quickbooks_calls": 2,
    }

    # Running again succeeds and clears the error.
    run(owner)
    status = status_of(owner)
    assert status["vendors"]["last_error"] is None
    assert status["vendors"]["record_count"] == 1


def test_a_racing_second_import_steps_aside(
    owner: SignedIn, company: Company, engine: Engine, app: FastAPI, intuit: FakeIntuit
) -> None:
    client = importer.open_client(
        engine, app.state.cipher, oauth_for(app, intuit), intuit.client(), company.tenant_id
    )
    with importer.import_lock(engine, company.tenant_id):
        run_import(engine, company.tenant_id, client, uuid4(), None)
    assert client.calls["read"] == 0
    assert last_audit(engine, company, "quickbooks_import_failed") is None


def test_unexpected_failure_is_recorded(company: Company, engine: Engine) -> None:
    def broken(_force: bool) -> str:
        raise qbo.NeedsReconnect

    with httpx.Client() as http:
        client = QboClient(http, "sandbox", "1", broken, limiter=RateLimiter(per_minute=10**6))
        with pytest.raises(qbo.NeedsReconnect):
            importer.import_all(engine, company.tenant_id, client)
    with tenant_transaction(engine, company.tenant_id) as conn:
        error = conn.execute(
            text("SELECT last_error FROM sync_state WHERE entity = 'customers'")
        ).scalar()
    assert error == "QuickBooks needs to be connected again."


def test_other_failures_are_described_plainly() -> None:
    assert importer._describe(ValueError("secret detail")) == "Import stopped (ValueError)."
