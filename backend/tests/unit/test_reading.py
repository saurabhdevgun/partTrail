"""From the AI's form to a draft: numbers, dates and matching to the company's records."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy")

from app.documents import reading  # noqa: E402
from app.documents.drafts import BillDraft, ExpenseDraft, InventoryDraft, InvoiceDraft  # noqa: E402
from app.documents.reading import Lists, build  # noqa: E402

pytestmark = pytest.mark.unit

ESSO, AXLE, RIDGEWAY = uuid4(), uuid4(), uuid4()
FUEL, CARD, BANK, SALES, COGS, STOCK, HST, PART = (uuid4() for _ in range(8))
LISTS = Lists(
    vendors={"esso": ESSO, "axle world inc": AXLE},
    customers={"ridgeway haulage": RIDGEWAY},
    expense_accounts={"Fuel": FUEL},
    payment_accounts={"Visa": (CARD, "Credit Card"), "Chequing": (BANK, "Bank")},
    tax_codes={"HST ON": HST},
    inventory_defaults={"income": SALES, "expense": COGS, "asset": STOCK},
    home_currency="CAD",
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("$1,234.567", Decimal("1234.57")),
        (12, Decimal("12.00")),
        ("-3.5", Decimal("-3.50")),
        (None, None),
        (True, None),
        ("n/a", None),
        ("1e20", None),
        ("", None),
        ("CAD 1 234,00", None),  # ambiguous: left for the person
        ("USD 12.50", Decimal("12.50")),
        (float("nan"), None),
    ],
)
def test_amounts(value: object, expected: Decimal | None) -> None:
    assert reading._decimal(value) == expected


def test_dates_and_part_numbers() -> None:
    assert reading._day("2026-11-21T10:00") == date(2026, 11, 21)
    assert reading._day("21/11/2026") is None and reading._day(None) is None
    assert reading.norm(" bc-3030 ") == "BC3030"


def test_an_expense_form() -> None:  # fmt: skip
    draft = build(
        "expense",
        {
            "vendor": "ESSO",
            "date": "2026-11-21",
            "doc_number": "48213",
            "payment": "card",
            "tax_inclusive": True,
            "total": "140.71",
            "lines": [
                {
                    "description": "Diesel",
                    "amount": 140.71,
                    "account": "Fuel",
                    "tax_code": "HST ON",
                },
                {"description": "Coffee", "qty": 2, "unit_price": "2.25", "account": "Meals"},
                {"description": "nothing"},
                "not a line",
            ],
        },
        LISTS,
        {},
    )
    assert isinstance(draft, ExpenseDraft)
    assert draft.vendor.id == ESSO and draft.vendor.name == "ESSO"
    assert (draft.payment_type, draft.payment_account_id) == ("CreditCard", CARD)
    assert draft.total == Decimal("140.71") and draft.tax_inclusive is True
    assert [(x.account_id, x.amount, x.tax_code_id) for x in draft.lines] == [
        (FUEL, Decimal("140.71"), HST),
        (None, Decimal("4.50"), None),
        (None, Decimal("0"), None),
    ]


@pytest.mark.parametrize(("payment", "kind", "account"), [("cash", "Cash", BANK),
                                                          ("Cheque", "Check", BANK),
                                                          (None, "CreditCard", CARD)])  # fmt: skip
def test_how_it_was_paid(payment: str | None, kind: str, account: object) -> None:
    draft = build("expense", {"payment": payment}, LISTS, {})
    assert isinstance(draft, ExpenseDraft)
    assert (draft.payment_type, draft.payment_account_id) == (kind, account)
    assert draft.vendor.id is None and draft.date is None


def test_a_bill_splits_part_lines_from_account_lines() -> None:
    draft = build(
        "bill",
        {
            "vendor": "Axle World Inc",
            "due_date": "2026-12-28",
            "lines": [
                {"part_number": "bc 3030", "qty": 4, "unit_price": 52, "tax_code": "HST ON"},
                {"part_number": "AD-9", "qty": 2, "amount": "300"},
                {"description": "Freight", "amount": 25, "account": "Fuel"},
            ],
        },
        LISTS,
        {"BC3030": PART},
    )
    assert isinstance(draft, BillDraft)
    assert draft.vendor.id == AXLE and draft.due_date == date(2026, 12, 28)
    assert [(x.item_id, x.qty, x.unit_price) for x in draft.item_lines] == [
        (PART, Decimal("4.0000"), Decimal("52.0000"))
    ]
    assert [(x.description, x.amount) for x in draft.lines] == [
        ("", Decimal("300.00")),  # AD-9 isn't a known part: an account line to finish
        ("Freight", Decimal("25.00")),
    ]


def test_an_invoice_form() -> None:
    draft = build(
        "invoice",
        {
            "customer": "Ridgeway Haulage",
            "lines": [
                {"part_number": "BC-3030", "qty": "2", "unit_price": "89.50"},
                {"part_number": "??", "qty": 0, "amount": 10},
                {"part_number": "X", "amount": None},
            ],
        },
        LISTS,
        {"BC3030": PART},
    )
    assert isinstance(draft, InvoiceDraft)
    assert draft.customer.id == RIDGEWAY
    assert [(x.item_id, x.qty, x.unit_price) for x in draft.item_lines] == [
        (PART, Decimal("2.0000"), Decimal("89.5000")),
        (None, Decimal("1"), Decimal("10.0000")),  # no quantity: 1
        (None, Decimal("1"), Decimal("0")),
    ]


def test_a_stock_list_form() -> None:
    draft = build(
        "inventory",
        {
            "parts": [
                {"part_number": "AD-9", "name": "Air dryer", "qty": 3, "unit_cost": "150"},
                {"part_number": "BC-3030", "qty": -2},
                {"part_number": "LONE"},
            ]
        },
        LISTS,
        {"BC3030": PART},
    )
    assert isinstance(draft, InventoryDraft)
    assert draft.date == date.today()
    assert (draft.income_account_id, draft.expense_account_id, draft.asset_account_id) == (
        SALES,
        COGS,
        STOCK,
    )
    first, known, lone = draft.parts
    assert (first.name, first.qty_on_hand, first.unit_cost) == (
        "Air dryer",
        Decimal("3.0000"),
        Decimal("150.0000"),
    )
    assert known.existing_item_id == PART and known.qty_on_hand == 0  # never below 0
    assert lone.name == "LONE"  # no name: the part number


def test_document_text_for_the_ai() -> None:
    table = {"table": [["SKU", "Qty"], ["BC", "4"]], "text": "ignored"}
    assert reading._document_text(table).endswith("SKU | Qty\nBC | 4")
    assert reading._document_text({"text": "x" * 20000}) == "x" * reading.MAX_TEXT
    assert reading._document_text({}) == ""


@pytest.mark.parametrize("raw", ["not json", "[1, 2]"])
def test_unusable_ai_answers(raw: str) -> None:
    with pytest.raises(reading.BadReading):
        reading._parse(raw)


def test_fenced_json_is_fine() -> None:
    assert reading._parse('```json\n{"a": 1}\n```') == {"a": 1}
