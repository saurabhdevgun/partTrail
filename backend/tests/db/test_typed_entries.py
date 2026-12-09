"""Invoices, bills, expenses and new parts typed in by hand, without uploading a file.

They go the same way as an upload's draft: checked, then confirmed by an owner or manager
before anything is written to QuickBooks.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.session import tenant_transaction
from tests.fake_intuit import FakeIntuit

from .ai_fakes import FakeModels
from .helpers import Company, SignedIn, invite_and_join, login_ok
from .test_posting import DOCS, ids, intuit, owner, post, stock

__all__ = ["intuit", "owner"]
pytestmark = pytest.mark.db


def start(who: SignedIn, **body: Any) -> Any:
    return who.client.post(f"{DOCS}/new", json=body, headers=who.headers)


def draft_of(who: SignedIn, doc_id: str) -> Any:
    r = who.client.get(f"{DOCS}/{doc_id}/draft", headers=who.headers)
    assert r.status_code == 200, r.text
    return r.json()


def save(who: SignedIn, doc_id: str, draft: dict[str, Any]) -> Any:
    r = who.client.put(f"{DOCS}/{doc_id}/draft", json=draft, headers=who.headers)
    assert r.status_code == 200, r.text
    return r.json()


def sales_person(app: FastAPI, owner: SignedIn, company: Company) -> SignedIn:
    email = f"typist@{company.slug}.test"
    client = invite_and_join(app, owner, company.slug, email, "sales")
    return SignedIn(client, login_ok(client, email), "")


def test_an_invoice_typed_from_a_customer_and_part_goes_to_quickbooks(
    app: FastAPI, owner: SignedIn, company: Company, intuit: FakeIntuit
) -> None:
    sales = sales_person(app, owner, company)
    customer = ids(company, "customers", "display_name", "Ridgeway Haulage")
    part = ids(company, "items", "sku", "BC-3030")
    r = start(sales, kind="invoice", customer_id=customer, item_id=part)
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]

    out = draft_of(sales, doc_id)
    draft = out["draft"]
    assert draft["kind"] == "invoice" and draft["date"]  # today, in the company's time zone
    assert draft["customer"]["id"] == customer and draft["customer"]["name"] == "Ridgeway Haulage"
    line = draft["item_lines"][0]
    assert line["item_id"] == part and line["part_number"] == "BC-3030"
    assert float(line["unit_price"]) == 89.5 and float(line["qty"]) == 1
    assert out["problems"] == ["Line 1 tax code: choose one."]

    hst = ids(company, "tax_codes", "name", "HST ON")
    line.update(qty="3", tax_code_id=hst)
    assert save(sales, doc_id, draft)["problems"] == []
    assert post(sales, doc_id).status_code == 403  # sales may type it, not send it
    result = post(owner, doc_id).json()
    assert result["qbo_type"] == "Invoice" and result["post_status"] == "posted"
    entity, sent = intuit.writes[-1]
    assert entity == "Invoice" and sent["CustomerRef"] == {"value": "58"}
    assert stock(company, "BC-3030") == 7

    listed = {d["id"]: d for d in owner.client.get(DOCS, headers=owner.headers).json()}
    entry = listed[doc_id]
    assert entry["source"] == "typed" and entry["filename"] == "Invoice"
    assert entry["file_type"] is None and entry["size_bytes"] is None
    assert entry["post_status"] == "posted"


def test_a_new_part_starts_with_the_usual_accounts(
    owner: SignedIn, company: Company, intuit: FakeIntuit
) -> None:
    doc_id = start(owner, kind="inventory").json()["id"]
    out = draft_of(owner, doc_id)
    draft = out["draft"]
    assert draft["income_account_id"] == ids(company, "accounts", "qbo_id", "79")
    assert draft["expense_account_id"] == ids(company, "accounts", "qbo_id", "80")
    assert draft["asset_account_id"] == ids(company, "accounts", "qbo_id", "81")
    assert draft["date"] and len(draft["parts"]) == 1
    assert out["problems"] == ["Part 1: enter a name."]

    draft["parts"][0].update(
        part_number="AD-9", name="Air dryer", qty_on_hand="2", unit_cost="150", list_price="240"
    )
    assert save(owner, doc_id, draft)["problems"] == []
    result = post(owner, doc_id).json()
    assert result["qbo_type"] == "Item" and len(result["qbo_ids"]) == 1
    entity, sent = intuit.writes[-1]
    assert entity == "Item" and sent["Sku"] == "AD-9" and sent["QtyOnHand"] == 2.0
    assert sent["IncomeAccountRef"] == {"value": "79"}
    assert ids(company, "items", "sku", "AD-9")


@pytest.mark.parametrize("kind", ["bill", "expense"])
def test_bills_and_expenses_can_be_typed_too(owner: SignedIn, kind: str) -> None:
    doc_id = start(owner, kind=kind).json()["id"]
    out = draft_of(owner, doc_id)
    assert out["draft"]["kind"] == kind and out["draft"]["date"]
    assert len(out["draft"]["lines"]) == 1
    assert out["problems"]  # nothing chosen yet


def test_there_is_no_file_to_download_or_read(owner: SignedIn, models: FakeModels) -> None:
    doc_id = start(owner, kind="invoice").json()["id"]
    assert owner.client.get(f"{DOCS}/{doc_id}/file", headers=owner.headers).status_code == 404
    r = owner.client.post(f"{DOCS}/{doc_id}/draft", json={"kind": "invoice"}, headers=owner.headers)
    assert r.status_code == 409 and "no file" in r.json()["detail"]
    assert models.requests == []  # no AI call for a typed entry
    r = owner.client.post(f"{DOCS}/{doc_id}/read", headers=owner.headers)
    assert r.status_code == 409
    detail = owner.client.get(f"{DOCS}/{doc_id}", headers=owner.headers).json()
    assert detail["status"] == "read" and detail["text"] is None and detail["source"] == "typed"


def test_unknown_or_foreign_records_are_not_filled_in(owner: SignedIn) -> None:
    r = start(owner, kind="invoice", customer_id=str(uuid4()), item_id=str(uuid4()))
    draft = draft_of(owner, r.json()["id"])["draft"]
    assert draft["customer"] == {"id": None, "name": "", "create": False}
    assert draft["item_lines"][0]["item_id"] is None


def test_typed_entries_can_be_discarded_and_are_audited(owner: SignedIn, company: Company) -> None:
    doc_id = start(owner, kind="bill").json()["id"]
    assert owner.client.delete(f"{DOCS}/{doc_id}", headers=owner.headers).status_code == 204
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        actions = (
            conn.execute(
                text("SELECT action FROM audit_log WHERE entity_id = :i ORDER BY seq"),
                {"i": doc_id},
            )
            .scalars()
            .all()
        )
    assert actions == ["document_typed", "document_deleted"]


@pytest.mark.parametrize(
    "body", [{}, {"kind": "quote"}, {"kind": "invoice", "customer_id": "not-an-id"}]
)
def test_what_cannot_be_started(owner: SignedIn, body: dict[str, Any]) -> None:
    assert start(owner, **body).status_code == 422


def test_viewers_cannot_type_entries(app: FastAPI, owner: SignedIn, company: Company) -> None:
    email = f"look@{company.slug}.test"
    client = invite_and_join(app, owner, company.slug, email, "viewer")
    viewer = SignedIn(client, login_ok(client, email), "")
    assert start(viewer, kind="invoice").status_code == 403


def test_a_file_row_must_still_carry_its_file(company: Company, owner: SignedIn) -> None:
    """The database refuses an upload without its file, and a typed entry with one."""
    with (
        pytest.raises(IntegrityError, match="documents_file"),
        tenant_transaction(company.engine, company.tenant_id) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO documents (tenant_id, uploaded_by, filename_enc) "
                "SELECT :t, id, '\\x00' FROM users LIMIT 1"
            ),
            {"t": company.tenant_id},
        )
    with (
        pytest.raises(IntegrityError, match="documents_typed_no_file"),
        tenant_transaction(company.engine, company.tenant_id) as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO documents (tenant_id, uploaded_by, filename_enc, source, "
                "content_enc) SELECT :t, id, '\\x00', 'typed', '\\x01' FROM users LIMIT 1"
            ),
            {"t": company.tenant_id},
        )
