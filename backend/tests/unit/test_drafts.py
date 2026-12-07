"""Drafts: their checks, warnings and the QuickBooks records they become (no database)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.documents import drafts
from app.documents.drafts import (
    AccountLine,
    BillDraft,
    ExpenseDraft,
    InventoryDraft,
    InvoiceDraft,
    ItemLine,
    Known,
    NewPart,
    Party,
)

pytestmark = pytest.mark.unit

VENDOR, CUSTOMER, PART = uuid4(), uuid4(), uuid4()
FUEL, OFFICE, CARD, BANK, SALES, COGS, STOCK = (uuid4() for _ in range(7))
HST, EXEMPT = uuid4(), uuid4()
UNSYNCED = uuid4()
GONE = uuid4()


def known(tax: bool = True) -> Known:
    return Known(
        vendors={VENDOR: "56", UNSYNCED: None},
        customers={CUSTOMER: "58"},
        items={PART: "11"},
        accounts={FUEL: "71", OFFICE: "72", CARD: "41", BANK: "35", SALES: "79", COGS: "80",
                  STOCK: "81"},
        account_types={FUEL: "Expense", OFFICE: "Expense", CARD: "Credit Card", BANK: "Bank",
                       SALES: "Income", COGS: "Cost of Goods Sold", STOCK: "Other Current Asset"},
        tax_codes={HST: "13", EXEMPT: "2"} if tax else {},
    )  # fmt: skip


def expense(**changes: object) -> ExpenseDraft:
    base = ExpenseDraft(
        date=date(2026, 11, 21),
        vendor=Party(id=VENDOR, name="Esso"),
        payment_type="CreditCard",
        payment_account_id=CARD,
        doc_number="48213",
        memo="Diesel",
        tax_inclusive=True,
        total=Decimal("140.71"),
        lines=[AccountLine(description="Diesel", account_id=FUEL, amount=Decimal("140.71"),
                           tax_code_id=HST)],
    )  # fmt: skip
    return base.model_copy(update=changes)


def test_a_complete_expense_is_ready_and_becomes_a_purchase() -> None:
    draft = expense()
    assert drafts.check(draft, known()) == []
    assert drafts.warnings(draft) == []
    entity, body = drafts.payload(draft, known(), "56")
    assert entity == "Purchase"
    assert body == {
        "TxnDate": "2026-11-21",
        "DocNumber": "48213",
        "PrivateNote": "Diesel",
        "GlobalTaxCalculation": "TaxInclusive",
        "PaymentType": "CreditCard",
        "AccountRef": {"value": "41"},
        "EntityRef": {"value": "56", "type": "Vendor"},
        "Line": [
            {
                "DetailType": "AccountBasedExpenseLineDetail",
                "Amount": 140.71,
                "Description": "Diesel",
                "AccountBasedExpenseLineDetail": {
                    "AccountRef": {"value": "71"},
                    "TaxCodeRef": {"value": "13"},
                },
            }
        ],
    }


def test_an_expense_needs_no_supplier_and_no_tax_codes_where_there_are_none() -> None:
    draft = expense(
        vendor=Party(),
        doc_number="",
        memo="",
        tax_inclusive=False,
        lines=[AccountLine(account_id=FUEL, amount=Decimal("5"))],
    )
    assert drafts.check(draft, known(tax=False)) == []
    entity, body = drafts.payload(draft, known(tax=False), None)
    assert "EntityRef" not in body and "GlobalTaxCalculation" not in body
    assert body["Line"][0]["AccountBasedExpenseLineDetail"] == {"AccountRef": {"value": "71"}}
    assert "Description" not in body["Line"][0]


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"date": None}, "Enter the date."),
        ({"payment_account_id": None}, "Paid from: choose one."),
        ({"payment_account_id": BANK}, "pick a card account for card payments"),
        ({"payment_type": "Cash", "payment_account_id": CARD}, "else a bank account"),
        ({"payment_account_id": GONE}, "Paid from: choose again"),
        ({"lines": []}, "Add at least one line."),
        ({"lines": [AccountLine(account_id=None, amount=Decimal(1), tax_code_id=HST)]},
         "Line 1 account: choose one."),
        ({"lines": [AccountLine(account_id=CARD, amount=Decimal(1), tax_code_id=HST)]},
         "Line 1 account: pick an expense account."),
        ({"lines": [AccountLine(account_id=FUEL, amount=Decimal(0), tax_code_id=HST)]},
         "Line 1: enter the amount."),
        ({"lines": [AccountLine(account_id=FUEL, amount=Decimal(1))]},
         "Line 1 tax code: choose one."),
        ({"vendor": Party(id=GONE)}, "Choose the supplier again"),
        ({"vendor": Party(id=UNSYNCED)}, "isn't in QuickBooks yet"),
        ({"vendor": Party(create=True, name="  ")}, "Type a name for the new supplier."),
    ],
)  # fmt: skip
def test_expense_problems(changes: dict[str, object], problem: str) -> None:
    found = drafts.check(expense(**changes), known())
    assert any(problem in p for p in found), found


def test_a_new_account_not_yet_in_quickbooks() -> None:
    k = known()
    k.accounts[FUEL] = None
    assert "Line 1 account: it isn't in QuickBooks yet. Run a QuickBooks sync first." in (
        drafts.check(expense(), k)
    )


def test_a_bill_with_account_and_part_lines() -> None:
    draft = BillDraft(
        date=date(2026, 11, 28),
        due_date=date(2026, 12, 28),
        vendor=Party(create=True, name="Axle World Inc"),
        lines=[AccountLine(account_id=OFFICE, amount=Decimal("12.50"), tax_code_id=HST)],
        item_lines=[ItemLine(item_id=PART, qty=Decimal(4), unit_price=Decimal("203"),
                             description="Air dryer", tax_code_id=HST)],
    )  # fmt: skip
    assert drafts.check(draft, known()) == []
    entity, body = drafts.payload(draft, known(), "77")
    assert entity == "Bill" and body["VendorRef"] == {"value": "77"}
    assert body["DueDate"] == "2026-12-28"
    assert body["GlobalTaxCalculation"] == "TaxExcluded"
    assert body["Line"][1] == {
        "DetailType": "ItemBasedExpenseLineDetail",
        "Amount": 812.0,
        "Description": "Air dryer",
        "ItemBasedExpenseLineDetail": {
            "ItemRef": {"value": "11"},
            "Qty": 4.0,
            "UnitPrice": 203.0,
            "TaxCodeRef": {"value": "13"},
        },
    }


def test_bill_problems() -> None:
    draft = BillDraft(
        date=date(2026, 1, 1),
        item_lines=[ItemLine(item_id=None, qty=Decimal(0), unit_price=Decimal(1))],
    )
    assert drafts.check(draft, known(tax=False)) == [
        "Choose the supplier, or add them as a new supplier.",
        "Line 1 part: choose one.",
        "Line 1: the quantity must be more than 0.",
    ]
    assert "Add at least one line." in drafts.check(BillDraft(date=date.today()), known())


def test_an_invoice() -> None:
    draft = InvoiceDraft(
        date=date(2026, 12, 1),
        customer=Party(id=CUSTOMER),
        doc_number="PO-778",
        item_lines=[ItemLine(item_id=PART, qty=Decimal("2.5"), unit_price=Decimal("89.995"),
                             tax_code_id=EXEMPT)],
    )  # fmt: skip
    assert drafts.check(draft, known()) == []
    entity, body = drafts.payload(draft, known(), "58")
    assert entity == "Invoice" and body["CustomerRef"] == {"value": "58"}
    assert "DueDate" not in body
    line = body["Line"][0]
    assert line["Amount"] == 224.99 and line["SalesItemLineDetail"]["Qty"] == 2.5
    with_due = draft.model_copy(update={"due_date": date(2027, 1, 1)})
    assert drafts.payload(with_due, known(), "58")[1]["DueDate"] == "2027-01-01"


def test_invoice_problems() -> None:
    draft = InvoiceDraft(date=date(2026, 12, 1), customer=Party(name="New Co"))
    assert drafts.check(draft, known()) == [
        "Choose the customer, or add them as a new customer.",
        "Add at least one line.",
    ]


def inventory(**changes: object) -> InventoryDraft:
    base = InventoryDraft(
        date=date(2026, 12, 1),
        income_account_id=SALES,
        expense_account_id=COGS,
        asset_account_id=STOCK,
        parts=[
            NewPart(part_number="AD-9", name="Air dryer", description="Bendix", qty_on_hand=
                    Decimal(2), unit_cost=Decimal("150"), list_price=Decimal("210")),
            NewPart(existing_item_id=PART, part_number="BC-3030", name="Brake chamber"),
        ],
    )  # fmt: skip
    return base.model_copy(update=changes)


def test_new_parts() -> None:
    draft = inventory()
    assert drafts.check(draft, known()) == []
    assert drafts.warnings(draft) == [
        "1 part(s) are already in your catalogue and will be left as is."
    ]
    assert drafts.part_payload(draft, draft.parts[0], known()) == {
        "Name": "Air dryer",
        "Type": "Inventory",
        "IncomeAccountRef": {"value": "79"},
        "Sku": "AD-9",
        "Description": "Bendix",
        "UnitPrice": 210.0,
        "PurchaseCost": 150.0,
        "TrackQtyOnHand": True,
        "QtyOnHand": 2.0,
        "InvStartDate": "2026-12-01",
        "ExpenseAccountRef": {"value": "80"},
        "AssetAccountRef": {"value": "81"},
    }
    service = NewPart(name="Brake job", type="service")
    assert drafts.part_payload(draft, service, known()) == {
        "Name": "Brake job",
        "Type": "Service",
        "IncomeAccountRef": {"value": "79"},
    }


def test_new_part_problems() -> None:
    nothing_new = inventory(parts=[NewPart(existing_item_id=PART, name="x")])
    assert drafts.check(nothing_new, known()) == ["There are no new parts to add."]
    broken = inventory(
        date=None,
        asset_account_id=None,
        parts=[NewPart(name=" ", qty_on_hand=Decimal(-1))],
    )
    assert drafts.check(broken, known()) == [
        "Inventory asset account: choose one.",
        "Enter the date the stock was counted.",
        "Part 1: enter a name.",
        "Part 1: the quantity can't be below 0.",
    ]
    services = inventory(income_account_id=None, parts=[NewPart(name="Labour", type="service")])
    assert drafts.check(services, known()) == ["Income account: choose one."]


def test_warnings() -> None:
    off = expense(total=Decimal("150.00"))
    assert drafts.warnings(off) == [
        "The lines add up to 140.71, but the document's total is 150.00."
    ]
    assert drafts.warnings(expense(total=Decimal("140.75"))) == []  # within 5 cents
    assert drafts.warnings(expense(tax_inclusive=False, total=Decimal("1"))) == []
    later = expense(date=date.today() + timedelta(days=3))
    assert drafts.warnings(later) == ["The date is in the future."]
    bill = BillDraft(
        tax_inclusive=True,
        total=Decimal("10"),
        lines=[AccountLine(amount=Decimal("4"))],
        item_lines=[ItemLine(qty=Decimal(2), unit_price=Decimal(3))],
    )
    assert drafts.lines_total(bill) == Decimal("10.00")
    assert drafts.warnings(bill) == []


def test_invoice_totals_and_a_bill_without_tax_codes_or_due_date() -> None:
    invoice = InvoiceDraft(item_lines=[ItemLine(qty=Decimal(3), unit_price=Decimal("2.5"))])
    assert drafts.lines_total(invoice) == Decimal("7.50")
    bill = BillDraft(
        date=date(2026, 1, 1),
        vendor=Party(id=VENDOR),
        item_lines=[ItemLine(item_id=PART, qty=Decimal(1), unit_price=Decimal(5))],
    )
    entity, body = drafts.payload(bill, known(tax=False), "56")
    assert "DueDate" not in body and "GlobalTaxCalculation" not in body
    assert "TaxCodeRef" not in body["Line"][0]["ItemBasedExpenseLineDetail"]


def test_drafts_round_trip_through_json() -> None:
    for draft in (expense(), inventory()):
        assert drafts.parse(drafts.dump(draft)) == draft


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "refund"},
        {"kind": "expense", "surprise": 1},
        {"kind": "expense", "lines": [{"amount": "1.234"}]},
        {"kind": "expense", "doc_number": "x" * 22},
        {"kind": "invoice", "item_lines": [{}] * 101},
    ],
)
def test_bad_drafts_are_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        drafts.parse(bad)


def test_an_unchecked_draft_cannot_become_a_record() -> None:
    with pytest.raises(ValueError, match="not checked"):
        drafts.payload(expense(payment_account_id=None), known(), None)


def test_ids_are_uuids() -> None:
    assert isinstance(expense().vendor.id, UUID)
