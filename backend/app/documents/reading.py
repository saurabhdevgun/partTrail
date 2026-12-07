"""Turn a read document into a draft, with the AI and then plain matching.

1. The AI reads the document's text (or table) and fills in a simple form for the kind of
   document: names, dates, lines and amounts as written. It may only choose account and tax
   names from the company's own lists. Supplier and customer names the company already has are
   masked on the way out and put back on the way in, like every AI call (app/ai/privacy.py).
2. Our code then matches what it wrote to real records: the supplier or customer by name, parts
   by part number, accounts and tax codes by name. Anything it can't match is left for the
   person to pick. Nothing is written to QuickBooks here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from app.ai.gateway import Gateway
from app.ai.privacy import Masker
from app.ai.providers import Message
from app.db.session import tenant_transaction
from app.documents import drafts
from app.documents.drafts import (
    AccountLine,
    BillDraft,
    ExpenseDraft,
    InventoryDraft,
    InvoiceDraft,
    ItemLine,
    NewPart,
    Party,
)

MAX_TEXT = 12_000
MAX_TABLE_ROWS = 200

SHAPES: dict[str, str] = {
    "expense": (
        '{"vendor": "who was paid", "date": "YYYY-MM-DD", "doc_number": "receipt number", '
        '"payment": "card|cash|cheque", "tax_inclusive": true, "total": 0.00, '
        '"lines": [{"description": "", "amount": 0.00, "account": "an expense account from the '
        'list", "tax_code": "a tax code from the list"}]}'
    ),
    "bill": (
        '{"vendor": "supplier", "date": "YYYY-MM-DD", "due_date": "YYYY-MM-DD", '
        '"doc_number": "bill or invoice number", "tax_inclusive": false, "total": 0.00, '
        '"lines": [{"part_number": "if it is a part", "description": "", "qty": 1, '
        '"unit_price": 0.00, "amount": 0.00, "account": "an expense account from the list", '
        '"tax_code": "a tax code from the list"}]}'
    ),
    "invoice": (
        '{"customer": "who is buying", "date": "YYYY-MM-DD", "due_date": "YYYY-MM-DD", '
        '"doc_number": "their order or PO number", "tax_inclusive": false, "total": 0.00, '
        '"lines": [{"part_number": "", "description": "", "qty": 1, "unit_price": 0.00, '
        '"tax_code": "a tax code from the list"}]}'
    ),
    "inventory": (
        '{"date": "YYYY-MM-DD", "parts": [{"part_number": "", "name": "", "description": "", '
        '"qty": 0, "unit_cost": 0.00, "list_price": 0.00}]}'
    ),
}

PROMPT = """You read documents for a heavy-truck parts supplier and fill in a {kind} form \
from them. Today is {today}; amounts are in {currency} unless the document says otherwise.

Rules:
- Use only what the document shows. Leave a field null when it isn't there; never guess an \
amount, date or name.
- Dates as YYYY-MM-DD. Amounts and quantities as plain numbers, no currency signs.
- Names may be placeholders such as [VENDOR_1]: copy them exactly.
- "account" and "tax_code": choose only from the lists below, exactly as written, or null.
- Receipts usually show prices with tax included: set tax_inclusive accordingly.

Expense accounts: {accounts}
Tax codes: {tax_codes}

Reply with one JSON object and nothing else, shaped like:
{shape}"""


def _decimal(value: Any, places: str = "0.01") -> Decimal | None:
    """A number the AI wrote: a JSON number, or text like "$1,234.50" or "CAD 12.50"."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = re.sub(r"^\s*(CAD|USD|C\$|US\$|\$)\s*|,(?=\d{3}\b)|\s+$", "", value)
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite() or abs(number) >= Decimal("1e12"):
        return None
    return number.quantize(Decimal(places), ROUND_HALF_UP)


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _text(value: Any, limit: int) -> str:
    return str(value).strip()[:limit] if isinstance(value, str | int | float) else ""


def norm(part_number: str) -> str:
    """As part_number_norm in the database: letters and digits only, upper case."""
    return re.sub(r"[^A-Z0-9]", "", part_number.upper())


@dataclass
class Lists:
    """The company's records, for matching names the AI wrote to real ones."""

    vendors: dict[str, UUID]  # lower-case name -> id
    customers: dict[str, UUID]
    expense_accounts: dict[str, UUID]  # name -> id
    payment_accounts: dict[str, tuple[UUID, str]]  # name -> (id, Bank | Credit Card)
    tax_codes: dict[str, UUID]
    inventory_defaults: dict[str, UUID | None]
    home_currency: str


def load_lists(conn: Connection) -> Lists:
    def pairs(sql: str) -> list[Any]:
        return list(conn.execute(text(sql)).all())

    accounts = pairs(
        "SELECT id, name, account_type, account_sub_type FROM accounts WHERE active "
        "AND qbo_id IS NOT NULL ORDER BY name"
    )

    def first(account_type: str, sub_type: str | None = None) -> UUID | None:
        for row in accounts:
            if row.account_type == account_type and sub_type in (None, row.account_sub_type):
                return row.id  # type: ignore[no-any-return]
        return None

    return Lists(
        vendors={r.name.lower(): r.id for r in pairs(
            "SELECT id, display_name AS name FROM vendors WHERE active")},
        customers={r.name.lower(): r.id for r in pairs(
            "SELECT id, display_name AS name FROM customers WHERE active")},
        expense_accounts={r.name: r.id for r in accounts if r.account_type in drafts.EXPENSE_TYPES},
        payment_accounts={
            r.name: (r.id, r.account_type)
            for r in accounts
            if r.account_type in ("Bank", "Credit Card")
        },
        tax_codes={r.name: r.id for r in pairs(
            "SELECT id, name FROM tax_codes WHERE active AND qbo_id IS NOT NULL ORDER BY name")},
        inventory_defaults={
            "income": first("Income", "SalesOfProductIncome") or first("Income"),
            "expense": first("Cost of Goods Sold"),
            "asset": first("Other Current Asset", "Inventory"),
        },
        home_currency=conn.execute(
            text("SELECT home_currency FROM tenants WHERE id = current_tenant_id()")
        ).scalar_one(),
    )  # fmt: skip


def _items_by_part_number(conn: Connection, part_numbers: list[str]) -> dict[str, UUID]:
    wanted = sorted({norm(p) for p in part_numbers if norm(p)})
    if not wanted:
        return {}
    rows = conn.execute(
        text("SELECT part_number_norm, id FROM items WHERE active AND part_number_norm = ANY(:p)"),
        {"p": wanted},
    ).all()
    return {row.part_number_norm: row.id for row in rows}


def _party(name: Any, known: dict[str, UUID]) -> Party:
    written = _text(name, 100)
    found = known.get(written.lower()) if written else None
    return Party(id=found, name=written)


def _lines(raw: Any) -> list[dict[str, Any]]:
    return [line for line in raw if isinstance(line, dict)] if isinstance(raw, list) else []


def build(
    kind: str, data: dict[str, Any], lists: Lists, items: dict[str, UUID]
) -> ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft:
    """Our draft from the AI's form, matching names to the company's records."""
    tax = lists.tax_codes

    def account_line(line: dict[str, Any]) -> AccountLine:
        amount = _decimal(line.get("amount"))
        if amount is None:
            qty, price = _decimal(line.get("qty"), "0.0001"), _decimal(line.get("unit_price"))
            amount = (qty * price).quantize(drafts.CENT) if qty and price else Decimal("0")
        return AccountLine(
            description=_text(line.get("description"), 1000),
            account_id=lists.expense_accounts.get(_text(line.get("account"), 200)),
            amount=amount,
            tax_code_id=tax.get(_text(line.get("tax_code"), 100)),
        )

    def item_line(line: dict[str, Any], item_id: UUID | None) -> ItemLine:
        qty = _decimal(line.get("qty"), "0.0001") or Decimal("1")
        price = _decimal(line.get("unit_price"), "0.0001")
        if price is None:
            amount = _decimal(line.get("amount"))
            price = (amount / qty).quantize(Decimal("0.0001")) if amount is not None else Decimal(0)
        return ItemLine(
            item_id=item_id,
            part_number=_text(line.get("part_number"), 100),
            description=_text(line.get("description"), 1000),
            qty=qty,
            unit_price=price,
            tax_code_id=tax.get(_text(line.get("tax_code"), 100)),
        )

    common: dict[str, Any] = {
        "date": _day(data.get("date")),
        "doc_number": _text(data.get("doc_number"), 21),
        "tax_inclusive": data.get("tax_inclusive") is True,
        "total": _decimal(data.get("total")),
    }
    lines = _lines(data.get("lines"))
    if kind == "expense":
        payment = {"cash": "Cash", "cheque": "Check", "check": "Check"}.get(
            _text(data.get("payment"), 10).lower(), "CreditCard"
        )
        wanted = {"CreditCard": "Credit Card"}.get(payment, "Bank")
        paid_from = next(
            (pid for pid, ptype in lists.payment_accounts.values() if ptype == wanted), None
        )
        return ExpenseDraft(
            **common,
            vendor=_party(data.get("vendor"), lists.vendors),
            payment_type=payment,  # type: ignore[arg-type]
            payment_account_id=paid_from,
            lines=[account_line(line) for line in lines][: drafts.MAX_LINES],
        )
    if kind == "bill":
        account_lines: list[AccountLine] = []
        part_lines: list[ItemLine] = []
        for line in lines[: drafts.MAX_LINES]:
            item = items.get(norm(_text(line.get("part_number"), 100)))
            if item is not None:
                part_lines.append(item_line(line, item))
            else:
                account_lines.append(account_line(line))
        return BillDraft(
            **common,
            vendor=_party(data.get("vendor"), lists.vendors),
            due_date=_day(data.get("due_date")),
            lines=account_lines,
            item_lines=part_lines,
        )
    if kind == "invoice":
        return InvoiceDraft(
            **common,
            customer=_party(data.get("customer"), lists.customers),
            due_date=_day(data.get("due_date")),
            item_lines=[
                item_line(line, items.get(norm(_text(line.get("part_number"), 100))))
                for line in lines[: drafts.MAX_LINES]
            ],
        )
    parts = []
    for part in _lines(data.get("parts"))[: drafts.MAX_PARTS]:
        number = _text(part.get("part_number"), 100)
        name = _text(part.get("name"), 100) or number
        parts.append(
            NewPart(
                existing_item_id=items.get(norm(number)),
                part_number=number,
                name=name,
                description=_text(part.get("description"), 4000),
                qty_on_hand=max(Decimal(0), _decimal(part.get("qty"), "0.0001") or Decimal(0)),
                unit_cost=_decimal(part.get("unit_cost"), "0.0001"),
                list_price=_decimal(part.get("list_price"), "0.0001"),
            )
        )
    defaults = lists.inventory_defaults
    return InventoryDraft(
        date=_day(data.get("date")) or date.today(),
        income_account_id=defaults["income"],
        expense_account_id=defaults["expense"],
        asset_account_id=defaults["asset"],
        parts=parts,
    )


def _document_text(result: dict[str, Any]) -> str:
    table = result.get("table")
    if table:
        rows = table[:MAX_TABLE_ROWS]
        return "Table rows (first row is usually the header):\n" + "\n".join(
            " | ".join(str(c) for c in row) for row in rows
        )
    return str(result.get("text") or "")[:MAX_TEXT]


class BadReading(ValueError):
    pass


def _parse(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise BadReading("The AI's reading wasn't usable. Try again.") from exc
    if not isinstance(data, dict):
        raise BadReading("The AI's reading wasn't usable. Try again.")
    return data


def read_with_ai(
    engine: Engine,
    gateway: Gateway,
    tenant_id: UUID,
    user_id: UUID,
    kind: str,
    result: dict[str, Any],
) -> ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft:
    """One AI call, then matching. `result` is what reading the document found."""
    with tenant_transaction(engine, tenant_id) as conn:
        lists = load_lists(conn)
        names = conn.execute(
            text(
                "SELECT 'vendor', display_name FROM vendors UNION ALL "
                "SELECT 'customer', display_name FROM customers"
            )
        ).all()
    masker = Masker((str(k), str(n)) for k, n in names)
    system = PROMPT.format(
        kind=kind,
        today=date.today().isoformat(),
        currency=lists.home_currency,
        accounts=", ".join(lists.expense_accounts) or "(none)",
        tax_codes=", ".join(lists.tax_codes) or "(none: leave tax_code null)",
        shape=SHAPES[kind],
    )
    hints = json.dumps(result.get("hints") or {})
    answer = gateway.complete(
        engine,
        tenant_id,
        user_id,
        purpose=f"document.{kind}",
        system=system,
        messages=[
            Message(
                "user",
                f"The document:\n{_document_text(result)}\n\nPatterns found in it: {hints}",
            )
        ],
        masker=masker,
        max_tokens=3000,
        json=True,
    )
    data = _parse(answer.text)
    part_numbers = [
        _text(line.get("part_number"), 100)
        for line in _lines(data.get("lines")) + _lines(data.get("parts"))
    ]
    with tenant_transaction(engine, tenant_id) as conn:
        items = _items_by_part_number(conn, part_numbers)
    return build(kind, data, lists, items)
