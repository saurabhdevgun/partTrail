"""After a write to QuickBooks: read back, compared with what was sent, kept in our tables.

PartTrail shows what QuickBooks holds, not what it asked for. A check that can't finish now is
finished by "Check again" or the next change sync.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from app import cli
from app.db.session import tenant_transaction
from app.documents import verify
from app.quickbooks.client import QboClient
from tests.fake_intuit import FakeIntuit

from .ai_fakes import FakeModels
from .conftest import DB_URL
from .helpers import Company, SignedIn
from .test_posting import DOCS, ids, intuit, owner, post
from .test_typed_entries import draft_of, save, start

__all__ = ["intuit", "owner"]
pytestmark = pytest.mark.db

RECORDS = "app.quickbooks.client.QboClient.records"


def invoice(owner: SignedIn, company: Company, qty: str = "2") -> str:
    """A typed invoice for Ridgeway Haulage: 2 x BC-3030, ready to post."""
    customer = ids(company, "customers", "display_name", "Ridgeway Haulage")
    part = ids(company, "items", "sku", "BC-3030")
    doc_id: str = start(owner, kind="invoice", customer_id=customer, item_id=part).json()["id"]
    draft = draft_of(owner, doc_id)["draft"]
    draft["item_lines"][0].update(qty=qty, tax_code_id=ids(company, "tax_codes", "name", "HST ON"))
    assert save(owner, doc_id, draft)["problems"] == []
    return doc_id


def ours(company: Company, qbo_id: str) -> Any:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        return conn.execute(
            text(
                "SELECT d.total, sum(l.qty) AS qty FROM sales_documents d "
                "JOIN sales_lines l ON l.document_id = d.id "
                "WHERE d.qbo_id = :q AND d.doc_type = 'invoice' GROUP BY d.total"
            ),
            {"q": qbo_id},
        ).one_or_none()


def test_a_post_is_read_back_checked_and_kept(
    owner: SignedIn, company: Company, intuit: FakeIntuit
) -> None:
    doc_id = invoice(owner, company)
    asked: list[str] = []
    real = QboClient.records

    def watch(client: Any, entity: str, wanted: list[str]) -> list[dict[str, Any]]:
        asked.append(entity)
        return real(client, entity, wanted)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(RECORDS, watch)
        result = post(owner, doc_id).json()
    assert result["post_status"] == "posted"
    assert result["verified_at"] and result["verify_note"] is None
    assert asked == ["Invoice", "Item"]  # read back first, then the stock counts
    kept = ours(company, result["qbo_ids"][0])
    assert kept is not None and float(kept.qty) == 2


def test_new_parts_are_read_back_too(owner: SignedIn, company: Company) -> None:
    doc_id = start(owner, kind="inventory").json()["id"]
    draft = draft_of(owner, doc_id)["draft"]
    draft["parts"][0].update(part_number="AD-9", name="Air dryer", qty_on_hand="1")
    save(owner, doc_id, draft)
    result = post(owner, doc_id).json()
    assert result["verified_at"] and result["verify_note"] is None
    assert ids(company, "items", "sku", "AD-9")


def test_when_reading_back_fails_it_is_checked_again_later(
    owner: SignedIn, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = invoice(owner, company)

    def down(*_a: object) -> None:
        raise httpx.ConnectError("QuickBooks went away")

    with monkeypatch.context() as m:
        m.setattr(RECORDS, down)
        result = post(owner, doc_id).json()
    assert result["post_status"] == "posted" and result["verified_at"] is None
    assert result["verify_note"] == verify.NOT_READ_BACK
    assert ours(company, result["qbo_ids"][0]) is not None  # QuickBooks' answer, meanwhile

    again = owner.client.post(f"{DOCS}/{doc_id}/check", headers=owner.headers)
    assert again.status_code == 200, again.text
    assert again.json()["verified_at"] and again.json()["verify_note"] is None
    nothing = owner.client.post(f"{DOCS}/{doc_id}/check", headers=owner.headers)
    assert nothing.status_code == 409  # already confirmed


def test_missing_when_read_back_is_flagged_and_not_kept(
    owner: SignedIn, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = invoice(owner, company)
    with monkeypatch.context() as m:
        m.setattr(RECORDS, lambda *_a: [])
        result = post(owner, doc_id).json()
    assert result["verify_note"] == verify.NOT_FOUND and result["verified_at"] is None
    assert ours(company, result["qbo_ids"][0]) is None


def test_a_record_stored_differently_is_flagged_and_quickbooks_copy_is_kept(
    owner: SignedIn, company: Company, intuit: FakeIntuit, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = invoice(owner, company)

    def changed(_client: object, entity: str, wanted: list[str]) -> list[dict[str, Any]]:
        found = [deepcopy(r) for r in intuit.companies[intuit.realm]["records"][entity]]
        found = [r for r in found if r["Id"] in wanted]
        if entity == "Invoice":
            found[0]["Line"][0]["SalesItemLineDetail"]["Qty"] = 1  # not the 2 that were sent
        return found

    with monkeypatch.context() as m:
        m.setattr(RECORDS, changed)
        result = post(owner, doc_id).json()
    assert result["verify_note"] == verify.DIFFERENT and result["verified_at"] is None
    assert float(ours(company, result["qbo_ids"][0]).qty) == 1  # what QuickBooks holds


def test_a_record_quickbooks_has_but_we_could_not_keep(
    owner: SignedIn, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = invoice(owner, company)

    def broken(*_a: object) -> None:
        raise RuntimeError("database away")

    with monkeypatch.context() as m:
        m.setattr("app.quickbooks.importer.apply_changes", broken)
        result = post(owner, doc_id).json()
    assert result["verify_note"] == verify.NOT_KEPT


def test_kept_check_counts_rows_in_our_tables(owner: SignedIn, company: Company) -> None:
    assert verify._kept_by_us(company.engine, company.tenant_id, "Invoice", ["424242"]) is False
    assert verify._kept_by_us(company.engine, company.tenant_id, "Nonsense", ["1"]) is False


def test_the_compared_facts() -> None:
    sent = {
        "CustomerRef": {"value": "58"},
        "Line": [
            {"Amount": 179, "SalesItemLineDetail": {"ItemRef": {"value": "11"}, "Qty": 2}},
        ],
    }
    stored = deepcopy(sent) | {"DocNumber": "1042", "TotalAmt": 202.27, "Id": "9001"}
    stored["Line"].append({"Amount": 179, "DetailType": "SubTotalLineDetail",
                           "SubTotalLineDetail": {}})  # fmt: skip
    assert verify.digest("Invoice", [sent]) == verify.digest("Invoice", [stored])
    stored["Line"][0]["Amount"] = 180
    assert verify.digest("Invoice", [sent]) != verify.digest("Invoice", [stored])
    inclusive = deepcopy(stored) | {"GlobalTaxCalculation": "TaxInclusive"}
    assert "amount" not in verify.facts("Invoice", inclusive)  # QuickBooks splits out the tax
    assert verify.facts("Invoice", {"Line": ["junk"], "CustomerRef": "x"}) == {
        "party": None,
        "lines": [],
        "amount": "0.00",
    }
    assert verify.facts("Purchase", {"EntityRef": {"value": "56"}, "Line": [
        {"Amount": "x", "AccountBasedExpenseLineDetail": {"AccountRef": {"value": "71"}}},
    ]})["lines"] == [["71", ""]]  # fmt: skip


def test_nothing_to_check_for_a_draft_that_was_never_sent(owner: SignedIn) -> None:
    doc_id = start(owner, kind="bill").json()["id"]
    r = owner.client.post(f"{DOCS}/{doc_id}/check", headers=owner.headers)
    assert r.status_code == 409


def test_the_15_minute_job_finishes_open_checks(
    app: FastAPI,
    owner: SignedIn,
    company: Company,
    intuit: FakeIntuit,
    models: FakeModels,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    doc_id = invoice(owner, company)
    with monkeypatch.context() as m:
        m.setattr(RECORDS, lambda *_a: [])
        assert post(owner, doc_id).json()["verified_at"] is None
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    monkeypatch.setenv("PARTTRAIL_QBO_CLIENT_ID", "test-client")
    monkeypatch.setenv("PARTTRAIL_QBO_CLIENT_SECRET", "test-secret")
    monkeypatch.setattr(cli, "make_http", intuit.client)
    assert cli.main(["sync-changes", "--slug", company.slug]) == 0
    assert "1 earlier post(s) confirmed" in capsys.readouterr().out
    assert draft_of(owner, doc_id)["verified_at"]


def test_checking_again_while_quickbooks_is_still_away(
    owner: SignedIn, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = invoice(owner, company)

    def down(*_a: object) -> None:
        raise httpx.ConnectError("QuickBooks went away")

    monkeypatch.setattr(RECORDS, down)
    assert post(owner, doc_id).json()["verify_note"] == verify.NOT_READ_BACK
    again = owner.client.post(f"{DOCS}/{doc_id}/check", headers=owner.headers).json()
    assert again["verify_note"] == verify.NOT_READ_BACK and again["verified_at"] is None


def test_quickbooks_has_it_but_our_tables_do_not(
    owner: SignedIn, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = invoice(owner, company)
    monkeypatch.setattr(verify, "_kept_by_us", lambda *_a: False)
    assert post(owner, doc_id).json()["verify_note"] == verify.NOT_KEPT
