"""From a read document to QuickBooks: AI draft, matching, checks, confirmed posting, once."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from app.db.session import tenant_transaction
from app.documents import drafts, reading
from tests.fake_intuit import FakeIntuit, fault

from .ai_fakes import FakeModels
from .helpers import Company, SignedIn, invite_and_join, login_ok, owner_with_2fa
from .test_quickbooks import BASE, connect, intuit, outcome

__all__ = ["intuit"]
pytestmark = pytest.mark.db

DOCS = "/api/documents"

RECORDS: dict[str, list[Any]] = {
    "Account": [
        {"Id": "71", "Name": "Fuel", "AccountType": "Expense", "AccountSubType": "Auto"},
        {"Id": "72", "Name": "Office Supplies", "AccountType": "Expense"},
        {"Id": "41", "Name": "Visa", "AccountType": "Credit Card"},
        {"Id": "35", "Name": "Chequing", "AccountType": "Bank"},
        {"Id": "79", "Name": "Sales of Product Income", "AccountType": "Income",
         "AccountSubType": "SalesOfProductIncome"},
        {"Id": "80", "Name": "Cost of Goods Sold", "AccountType": "Cost of Goods Sold"},
        {"Id": "81", "Name": "Inventory Asset", "AccountType": "Other Current Asset",
         "AccountSubType": "Inventory"},
    ],
    "TaxCode": [
        {"Id": "13", "Name": "HST ON", "Taxable": True},
        {"Id": "2", "Name": "Exempt", "Taxable": False},
    ],
    "Vendor": [{"Id": "56", "DisplayName": "Esso Fuel"}],
    "Customer": [{"Id": "58", "DisplayName": "Ridgeway Haulage"}],
    "Item": [{"Id": "11", "Name": "Brake chamber", "Sku": "BC-3030", "Type": "Inventory",
              "UnitPrice": 89.5, "TrackQtyOnHand": True, "QtyOnHand": 10}],
}  # fmt: skip

EXPENSE_FORM = {
    "vendor": "[VENDOR_1]",
    "date": "2026-11-21",
    "doc_number": "48213",
    "payment": "card",
    "tax_inclusive": True,
    "total": 140.71,
    "lines": [{"description": "Diesel", "amount": 140.71, "account": "Fuel", "tax_code": "HST ON"}],
}


@pytest.fixture
def owner(app: FastAPI, company: Company, intuit: FakeIntuit, models: FakeModels) -> SignedIn:
    intuit.companies[intuit.realm]["records"] = deepcopy(RECORDS)
    signed_in = owner_with_2fa(company)
    assert outcome(connect(app, signed_in, intuit)) == {"connected": "1"}
    assert signed_in.client.post(f"{BASE}/import", headers=signed_in.headers).status_code == 202
    r = signed_in.client.put(
        "/api/ai/settings",
        json={
            "enabled": True,
            "provider": "anthropic",
            "model": "claude-sonnet-5-5",
            "key_source": "platform",
            "monthly_limit_usd": "25.00",
            "accept_terms": True,
        },
        headers=signed_in.headers,
    )
    assert r.status_code == 200, r.text
    return signed_in


def upload(who: SignedIn, data: bytes, name: str = "receipt.csv") -> str:
    r = who.client.post(DOCS, content=data, headers={**who.headers, "X-File-Name": quote(name)})
    assert r.status_code == 201, r.text
    doc_id: str = r.json()["id"]
    return doc_id


RECEIPT = b"ESSO FUEL,Receipt 48213\nDiesel,140.71\nTOTAL,140.71\n"


def make_draft(
    who: SignedIn, models: FakeModels, doc_id: str, form: dict[str, Any], kind: str
) -> Any:
    models.replies = [json.dumps(form)]
    r = who.client.post(f"{DOCS}/{doc_id}/draft", json={"kind": kind}, headers=who.headers)
    assert r.status_code == 200, r.text
    return r.json()


def post(who: SignedIn, doc_id: str) -> httpx.Response:
    return who.client.post(f"{DOCS}/{doc_id}/post", json={"confirm": True}, headers=who.headers)


def stock(company: Company, part_number: str) -> float:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        found = conn.execute(
            text("SELECT qty_on_hand FROM items WHERE part_number = :p"), {"p": part_number}
        ).scalar_one()
    return float(found)


def ids(company: Company, table: str, column: str, value: str) -> str:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        found = conn.execute(
            text(f"SELECT id FROM {table} WHERE {column} = :v"),  # noqa: S608
            {"v": value},
        ).scalar_one()
    return str(found)


# ---------------------------------------------------------------------------------------------
# The whole way, for each kind
# ---------------------------------------------------------------------------------------------


def test_a_receipt_becomes_an_expense_in_quickbooks(
    owner: SignedIn, company: Company, models: FakeModels, intuit: FakeIntuit
) -> None:
    doc_id = upload(owner, RECEIPT)
    body = make_draft(owner, models, doc_id, EXPENSE_FORM, "expense")
    # The AI never saw the supplier's real name.
    assert "Esso" not in json.dumps(models.body(0)) and "[VENDOR_1]" in json.dumps(models.body(0))
    draft = body["draft"]
    assert draft["vendor"]["id"] == ids(company, "vendors", "qbo_id", "56")
    assert draft["payment_account_id"] == ids(company, "accounts", "qbo_id", "41")
    assert draft["lines"][0]["account_id"] == ids(company, "accounts", "qbo_id", "71")
    assert draft["lines"][0]["tax_code_id"] == ids(company, "tax_codes", "qbo_id", "13")
    assert body["problems"] == [] and body["warnings"] == [] and body["post_status"] is None

    posted = post(owner, doc_id)
    assert posted.status_code == 200, posted.text
    result = posted.json()
    assert result["post_status"] == "posted" and result["qbo_type"] == "Purchase"
    listed = owner.client.get("/api/documents").json()
    assert [d["post_status"] for d in listed if d["id"] == doc_id] == ["posted"]
    entity, sent = intuit.writes[-1]
    assert entity == "Purchase"
    assert sent["AccountRef"] == {"value": "41"} and sent["EntityRef"]["value"] == "56"
    assert sent["GlobalTaxCalculation"] == "TaxInclusive"
    # Written through: the dashboards see it now, not after the next sync.
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        total = conn.execute(
            text("SELECT total FROM purchase_documents WHERE qbo_id = :q"),
            {"q": result["qbo_ids"][0]},
        ).scalar_one()
        actions = (
            conn.execute(
                text("SELECT action FROM audit_log WHERE entity = 'document' ORDER BY seq")
            )
            .scalars()
            .all()
        )
    assert float(total) == 140.71
    assert actions == ["document_uploaded", "document_drafted", "document_posted"]

    assert post(owner, doc_id).status_code == 409  # never twice
    again = owner.client.put(f"{DOCS}/{doc_id}/draft", json=draft, headers=owner.headers)
    assert again.status_code == 409


def test_a_bill_from_a_new_supplier_with_a_part_line(
    owner: SignedIn, company: Company, models: FakeModels, intuit: FakeIntuit
) -> None:
    doc_id = upload(owner, b"Brand New Supply,INV-77\nBC-3030,4,52\n", "bill.csv")
    form = {
        "vendor": "Brand New Supply",
        "date": "2026-11-28",
        "due_date": "2026-12-28",
        "doc_number": "INV-77",
        "lines": [
            {"part_number": "bc 3030", "qty": 4, "unit_price": 52, "tax_code": "HST ON"},
            {"description": "Freight", "amount": 25, "account": "Office Supplies",
             "tax_code": "HST ON"},
        ],
    }  # fmt: skip
    body = make_draft(owner, models, doc_id, form, "bill")
    assert body["problems"] == ["Choose the supplier, or add them as a new supplier."]
    draft = body["draft"]
    draft["vendor"]["create"] = True
    edited = owner.client.put(f"{DOCS}/{doc_id}/draft", json=draft, headers=owner.headers)
    assert edited.status_code == 200 and edited.json()["problems"] == []

    result = post(owner, doc_id).json()
    assert result["qbo_type"] == "Bill"
    assert [e for e, _ in intuit.writes] == ["Vendor", "Bill"]
    vendor_body, bill_body = (b for _, b in intuit.writes)
    assert vendor_body == {"DisplayName": "Brand New Supply"}
    assert bill_body["Line"][1]["ItemBasedExpenseLineDetail"]["ItemRef"] == {"value": "11"}
    assert ids(company, "vendors", "display_name", "Brand New Supply")  # written through
    assert stock(company, "BC-3030") == 14  # bought 4: QuickBooks raised it, and so did we


def test_an_order_becomes_an_invoice_drafted_by_sales_posted_by_the_owner(
    app: FastAPI, owner: SignedIn, company: Company, models: FakeModels, intuit: FakeIntuit
) -> None:
    sales_client = invite_and_join(app, owner, company.slug, f"s@{company.slug}.test", "sales")
    sales = SignedIn(sales_client, login_ok(sales_client, f"s@{company.slug}.test"), "")
    doc_id = upload(sales, b"PO-778 Ridgeway Haulage\nBC-3030,2,89.50\n", "order.csv")
    form = {
        "customer": "[CUSTOMER_1]",
        "date": "2026-12-01",
        "doc_number": "PO-778",
        "lines": [{"part_number": "BC-3030", "qty": 2, "unit_price": 89.5, "tax_code": "HST ON"}],
    }
    body = make_draft(sales, models, doc_id, form, "invoice")
    assert body["problems"] == []
    assert post(sales, doc_id).status_code == 403  # sales may draft, not send
    result = post(owner, doc_id).json()
    assert result["qbo_type"] == "Invoice"
    assert intuit.writes[-1][1]["CustomerRef"] == {"value": "58"}
    assert stock(company, "BC-3030") == 8  # sold 2: our copy shows it straight away


def test_a_stock_list_adds_only_new_parts(
    owner: SignedIn, company: Company, models: FakeModels, intuit: FakeIntuit
) -> None:
    doc_id = upload(
        owner, b"SKU,Name,Qty,Cost\nAD-9,Air dryer,3,150\nBC-3030,Brake,2,52\n", "stock.csv"
    )
    form = {
        "date": "2026-12-01",
        "parts": [
            {"part_number": "AD-9", "name": "Air dryer", "qty": 3, "unit_cost": 150},
            {"part_number": "BC-3030", "name": "Brake chamber", "qty": 2},
        ],
    }
    body = make_draft(owner, models, doc_id, form, "inventory")
    assert body["problems"] == []
    assert body["warnings"] == ["1 part(s) are already in your catalogue and will be left as is."]
    result = post(owner, doc_id).json()
    assert result["qbo_type"] == "Item" and len(result["qbo_ids"]) == 1
    entity, sent = intuit.writes[-1]
    assert entity == "Item" and sent["Sku"] == "AD-9"
    assert sent["AssetAccountRef"] == {"value": "81"} and sent["QtyOnHand"] == 3.0
    assert ids(company, "items", "sku", "AD-9")


# ---------------------------------------------------------------------------------------------
# Safety: once only, refusals, retries
# ---------------------------------------------------------------------------------------------


def test_a_refusal_is_explained_and_the_retry_uses_the_same_request_id(
    owner: SignedIn, company: Company, models: FakeModels, intuit: FakeIntuit
) -> None:
    doc_id = upload(owner, RECEIPT)
    make_draft(owner, models, doc_id, EXPENSE_FORM, "expense")
    intuit.api_script = [fault(400, "ValidationFault", "Account is inactive", "6000")]
    refused = post(owner, doc_id)
    assert refused.status_code == 502 and "Account is inactive" in refused.json()["detail"]
    state = owner.client.get(f"{DOCS}/{doc_id}/draft").json()
    assert state["post_status"] == "failed" and state["post_error"] == "Account is inactive"

    assert post(owner, doc_id).json()["post_status"] == "posted"
    writes = [r for r in intuit.requests if "requestid" in r.url.params]
    request_ids = [r.url.params["requestid"] for r in writes]
    assert len(request_ids) == 2 and len(set(request_ids)) == 1


def test_a_post_cut_off_midway_can_be_finished_without_a_double(
    owner: SignedIn, company: Company, models: FakeModels, intuit: FakeIntuit
) -> None:
    doc_id = upload(owner, RECEIPT)
    make_draft(owner, models, doc_id, EXPENSE_FORM, "expense")
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        conn.execute(
            text(
                "UPDATE documents SET post_status = 'posting', posted_at = now(), "
                "request_id = gen_random_uuid() WHERE id = :i"
            ),
            {"i": doc_id},
        )
    assert post(owner, doc_id).json()["detail"] == "It's being sent right now."
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        conn.execute(
            text("UPDATE documents SET posted_at = now() - interval '11 minutes' WHERE id = :i"),
            {"i": doc_id},
        )
    assert post(owner, doc_id).json()["post_status"] == "posted"


def test_not_ready_lists_what_to_fix(
    owner: SignedIn, models: FakeModels, intuit: FakeIntuit
) -> None:
    doc_id = upload(owner, RECEIPT)
    make_draft(owner, models, doc_id, {"lines": [{"amount": 5}]}, "expense")
    r = post(owner, doc_id)
    assert r.status_code == 422
    assert r.json()["problems"][:2] == ["Enter the date.", "Line 1 account: choose one."]
    assert intuit.writes == []
    assert post(owner, upload(owner, b"x,y\n1,2\n", "other.csv")).json()["problems"] == [
        "Make a draft first."
    ]


def test_posting_needs_confirmation_and_quickbooks(
    owner: SignedIn, company: Company, models: FakeModels
) -> None:
    doc_id = upload(owner, RECEIPT)
    make_draft(owner, models, doc_id, EXPENSE_FORM, "expense")
    r = owner.client.post(f"{DOCS}/{doc_id}/post", json={"confirm": False}, headers=owner.headers)
    assert r.status_code == 422
    owner.client.post(f"{BASE}/disconnect", headers=owner.headers)
    assert post(owner, doc_id).json()["detail"] == "Connect QuickBooks first."


def test_unexpected_failures_are_recorded(
    owner: SignedIn, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = upload(owner, RECEIPT)
    make_draft(owner, models, doc_id, EXPENSE_FORM, "expense")

    def broken(*_a: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(drafts, "payload", broken)
    assert post(owner, doc_id).status_code == 500
    state = owner.client.get(f"{DOCS}/{doc_id}/draft").json()
    assert (
        state["post_status"] == "failed"
        and state["post_error"] == "Something went wrong. Try again."
    )


# ---------------------------------------------------------------------------------------------
# Making and editing drafts
# ---------------------------------------------------------------------------------------------


def test_drafts_start_from_the_first_guess(owner: SignedIn, models: FakeModels) -> None:
    doc_id = upload(
        owner, b"SKU,Description,Qty on hand,Unit cost\nAD-9,Air dryer,3,150\n", "stock.csv"
    )
    models.replies = [json.dumps({"parts": []})]
    r = owner.client.post(f"{DOCS}/{doc_id}/draft", json={}, headers=owner.headers)
    assert r.json()["draft"]["kind"] == "inventory"
    unknown = upload(owner, b"a,b\n1,2\n", "scan.csv")
    r = owner.client.post(f"{DOCS}/{unknown}/draft", json={}, headers=owner.headers)
    assert r.status_code == 422 and "Choose what this is" in r.json()["detail"]


def test_draft_refusals(
    owner: SignedIn, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.documents import extract

    def unreadable(*_a: object) -> None:
        raise extract.Unsupported("damaged")

    monkeypatch.setattr(extract, "extract", unreadable)
    failed = upload(owner, b"q,w\n1,2\n", "bad.csv")
    monkeypatch.undo()
    r = owner.client.post(f"{DOCS}/{failed}/draft", json={"kind": "expense"}, headers=owner.headers)
    assert r.status_code == 409

    doc_id = upload(owner, RECEIPT)
    models.replies = ["this is not json"]
    r = owner.client.post(f"{DOCS}/{doc_id}/draft", json={"kind": "expense"}, headers=owner.headers)
    assert r.status_code == 502 and "wasn't usable" in r.json()["detail"]

    bad = owner.client.put(f"{DOCS}/{doc_id}/draft", json={"kind": "refund"}, headers=owner.headers)
    assert bad.status_code == 422
    assert owner.client.get(f"{DOCS}/{doc_id}/draft").json()["draft"] is None


def test_drafts_need_the_ai_turned_on(owner: SignedIn, models: FakeModels) -> None:
    owner.client.put(
        "/api/ai/settings",
        json={"enabled": False, "provider": "anthropic", "model": "claude-sonnet-5-5",
              "key_source": "platform", "monthly_limit_usd": "25.00"},
        headers=owner.headers,
    )  # fmt: skip
    doc_id = upload(owner, RECEIPT)
    r = owner.client.post(f"{DOCS}/{doc_id}/draft", json={"kind": "expense"}, headers=owner.headers)
    assert r.status_code == 409 and models.requests == []


def test_the_pick_lists(owner: SignedIn) -> None:
    ref = owner.client.get(f"{DOCS}/reference").json()
    assert [a["name"] for a in ref["expense_accounts"]] == ["Cost of Goods Sold", "Fuel",
                                                            "Office Supplies"]  # fmt: skip
    assert [a["name"] for a in ref["payment_accounts"]] == ["Chequing", "Visa"]
    assert [a["name"] for a in ref["income_accounts"]] == ["Sales of Product Income"]
    assert [a["name"] for a in ref["cogs_accounts"]] == ["Cost of Goods Sold"]
    assert [a["name"] for a in ref["asset_accounts"]] == ["Inventory Asset"]
    assert [t["name"] for t in ref["tax_codes"]] == ["Exempt", "HST ON"]
    assert [v["name"] for v in ref["vendors"]] == ["Esso Fuel"]


def test_an_expense_without_a_supplier(
    owner: SignedIn, models: FakeModels, intuit: FakeIntuit
) -> None:
    doc_id = upload(owner, RECEIPT)
    form = {key: value for key, value in EXPENSE_FORM.items() if key != "vendor"}
    assert make_draft(owner, models, doc_id, form, "expense")["problems"] == []
    assert post(owner, doc_id).json()["post_status"] == "posted"
    assert "EntityRef" not in intuit.writes[-1][1]


def test_pick_lists_for_a_company_without_accounts(company: Company) -> None:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        lists = reading.load_lists(conn)
    assert lists.inventory_defaults == {"income": None, "expense": None, "asset": None}
    assert lists.expense_accounts == {} and lists.home_currency == "CAD"


def test_a_stock_refresh_that_fails_leaves_the_post_in_place(
    owner: SignedIn, company: Company, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = upload(owner, b"PO-9 Ridgeway Haulage\nBC-3030,1,89.50\n", "order.csv")
    form = {
        "customer": "[CUSTOMER_1]",
        "date": "2026-12-01",
        "lines": [{"part_number": "BC-3030", "qty": 1, "unit_price": 89.5, "tax_code": "HST ON"}],
    }
    make_draft(owner, models, doc_id, form, "invoice")

    def down(*_a: object) -> None:
        raise httpx.ConnectError("QuickBooks went away")

    monkeypatch.setattr("app.quickbooks.client.QboClient.items", down)
    result = post(owner, doc_id).json()
    assert result["post_status"] == "posted"
    assert stock(company, "BC-3030") == 10  # not yet: the next sync brings it in line


def test_selling_more_than_in_stock_is_flagged_before_posting(
    owner: SignedIn, models: FakeModels
) -> None:
    doc_id = upload(owner, b"PO-10 Ridgeway Haulage\nBC-3030,12,89.50\n", "big-order.csv")
    form = {
        "customer": "[CUSTOMER_1]",
        "date": "2026-12-01",
        "lines": [{"part_number": "BC-3030", "qty": 12, "unit_price": 89.5, "tax_code": "HST ON"}],
    }
    body = make_draft(owner, models, doc_id, form, "invoice")
    assert body["problems"] == []
    assert body["warnings"] == [
        "Line 1: this sells 12 but only 10 are in stock. QuickBooks will show a count below 0."
    ]
