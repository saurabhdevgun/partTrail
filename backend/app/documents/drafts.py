"""Drafts: what will be written to QuickBooks, as a person checks and corrects it.

A draft names things by our own ids (vendor, customer, part, account, tax code), so a person
picks from real records rather than typing names. check() lists what still stops it from being
posted, in plain words; warnings() lists what looks odd but may be right. payload() builds the
exact QuickBooks record, from the draft and the QuickBooks ids of what it refers to.

Kinds:
    expense    a Purchase: already paid by card, cash or cheque, against expense accounts
    bill       a Bill to pay later: expense-account lines and/or part lines
    invoice    an Invoice to a customer: part lines
    inventory  new parts (Items) for the catalogue; parts that already exist are left alone
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

Kind = Literal["expense", "bill", "invoice", "inventory"]
CENT = Decimal("0.01")
Money = Annotated[Decimal, Field(ge=Decimal("-1e12"), le=Decimal("1e12"), decimal_places=2)]
Price = Annotated[Decimal, Field(ge=Decimal("-1e12"), le=Decimal("1e12"), decimal_places=4)]
Qty = Annotated[Decimal, Field(ge=Decimal("-1e9"), le=Decimal("1e9"), decimal_places=4)]
Text = Annotated[str, Field(max_length=1000)]
MAX_LINES = 100
MAX_PARTS = 200
TOTAL_TOLERANCE = Decimal("0.05")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Party(_Model):
    """A vendor or customer: an existing one (id), or a new one to create with this name."""

    id: UUID | None = None
    name: Annotated[str, Field(max_length=100)] = ""
    create: bool = False


class AccountLine(_Model):
    description: Text = ""
    account_id: UUID | None = None
    amount: Money = Decimal("0")
    tax_code_id: UUID | None = None


class ItemLine(_Model):
    item_id: UUID | None = None
    part_number: Annotated[str, Field(max_length=100)] = ""  # as read, to help pick the part
    description: Text = ""
    qty: Qty = Decimal("1")
    unit_price: Price = Decimal("0")
    tax_code_id: UUID | None = None

    @property
    def amount(self) -> Decimal:
        return (self.qty * self.unit_price).quantize(CENT, ROUND_HALF_UP)


class _Common(_Model):
    date: dt.date | None = None
    doc_number: Annotated[str, Field(max_length=21)] = ""  # QuickBooks allows 21 characters
    memo: Text = ""
    tax_inclusive: bool = False  # amounts include tax (receipts usually do)
    total: Money | None = None  # the total as read from the document, to check against


class ExpenseDraft(_Common):
    kind: Literal["expense"] = "expense"
    vendor: Party = Party()
    payment_type: Literal["CreditCard", "Cash", "Check"] = "CreditCard"
    payment_account_id: UUID | None = None  # the card or bank account it was paid from
    lines: Annotated[list[AccountLine], Field(max_length=MAX_LINES)] = []


class BillDraft(_Common):
    kind: Literal["bill"] = "bill"
    vendor: Party = Party()
    due_date: dt.date | None = None
    lines: Annotated[list[AccountLine], Field(max_length=MAX_LINES)] = []
    item_lines: Annotated[list[ItemLine], Field(max_length=MAX_LINES)] = []


class InvoiceDraft(_Common):
    kind: Literal["invoice"] = "invoice"
    customer: Party = Party()
    due_date: dt.date | None = None
    item_lines: Annotated[list[ItemLine], Field(max_length=MAX_LINES)] = []


class NewPart(_Model):
    existing_item_id: UUID | None = None  # already in the catalogue: left as it is
    part_number: Annotated[str, Field(max_length=100)] = ""
    name: Annotated[str, Field(max_length=100)] = ""
    description: Annotated[str, Field(max_length=4000)] = ""
    type: Literal["inventory", "non_inventory", "service"] = "inventory"
    qty_on_hand: Qty = Decimal("0")
    unit_cost: Price | None = None
    list_price: Price | None = None


class InventoryDraft(_Model):
    kind: Literal["inventory"] = "inventory"
    date: dt.date | None = None  # stock counted as of
    income_account_id: UUID | None = None
    expense_account_id: UUID | None = None  # cost of goods sold
    asset_account_id: UUID | None = None  # inventory asset
    parts: Annotated[list[NewPart], Field(max_length=MAX_PARTS)] = []


AnyDraft = ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft
Draft = Annotated[AnyDraft, Field(discriminator="kind")]
DRAFT: TypeAdapter[AnyDraft] = TypeAdapter(Draft)
KINDS: tuple[str, ...] = ("expense", "bill", "invoice", "inventory")


def parse(data: Any) -> ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft:
    return DRAFT.validate_python(data)


def dump(draft: ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft) -> dict[str, Any]:
    dumped: dict[str, Any] = draft.model_dump(mode="json")
    return dumped


# ---------------------------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------------------------


@dataclass
class Known:
    """The company's records a draft may refer to: our id -> QuickBooks id (None if not
    linked to QuickBooks yet), and each account's type."""

    vendors: dict[UUID, str | None] = field(default_factory=dict)
    customers: dict[UUID, str | None] = field(default_factory=dict)
    items: dict[UUID, str | None] = field(default_factory=dict)
    accounts: dict[UUID, str | None] = field(default_factory=dict)
    account_types: dict[UUID, str] = field(default_factory=dict)
    tax_codes: dict[UUID, str | None] = field(default_factory=dict)
    stock: dict[UUID, Decimal] = field(default_factory=dict)  # inventory parts' count on hand

    @property
    def uses_tax_codes(self) -> bool:
        return bool(self.tax_codes)


EXPENSE_TYPES = frozenset({"Expense", "Other Expense", "Cost of Goods Sold", "Fixed Asset"})
PAYMENT_TYPES = {"CreditCard": frozenset({"Credit Card"}), "Cash": frozenset({"Bank"}),
                 "Check": frozenset({"Bank"})}  # fmt: skip


def _party(problems: list[str], party: Party, known: dict[UUID, str | None], who: str) -> None:
    if party.id is not None:
        if party.id not in known:
            problems.append(f"Choose the {who} again: that one is no longer there.")
        elif known[party.id] is None:
            problems.append(f"That {who} isn't in QuickBooks yet. Run a QuickBooks sync first.")
    elif party.create:
        if not party.name.strip():
            problems.append(f"Type a name for the new {who}.")
    else:
        problems.append(f"Choose the {who}, or add them as a new {who}.")


def _ref(problems: list[str], value: UUID | None, known: dict[UUID, str | None], what: str) -> None:
    if value is None:
        problems.append(f"{what}: choose one.")
    elif value not in known:
        problems.append(f"{what}: choose again, that one is no longer there.")
    elif known[value] is None:
        problems.append(f"{what}: it isn't in QuickBooks yet. Run a QuickBooks sync first.")


def _account_lines(problems: list[str], lines: list[AccountLine], known: Known) -> None:
    for n, line in enumerate(lines, start=1):
        _ref(problems, line.account_id, known.accounts, f"Line {n} account")
        if line.account_id in known.account_types and (
            known.account_types[line.account_id] not in EXPENSE_TYPES
        ):
            problems.append(f"Line {n} account: pick an expense account.")
        if line.amount == 0:
            problems.append(f"Line {n}: enter the amount.")
        if known.uses_tax_codes:
            _ref(problems, line.tax_code_id, known.tax_codes, f"Line {n} tax code")


def _item_lines(problems: list[str], lines: list[ItemLine], known: Known, first: int) -> None:
    for n, line in enumerate(lines, start=first):
        _ref(problems, line.item_id, known.items, f"Line {n} part")
        if line.qty <= 0:
            problems.append(f"Line {n}: the quantity must be more than 0.")
        if known.uses_tax_codes:
            _ref(problems, line.tax_code_id, known.tax_codes, f"Line {n} tax code")


def check(
    draft: ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft, known: Known
) -> list[str]:
    """What stops this draft from being posted. Empty: ready."""
    problems: list[str] = []
    if isinstance(draft, InventoryDraft):
        new = [p for p in draft.parts if p.existing_item_id is None]
        if not new:
            problems.append("There are no new parts to add.")
        if any(p.type == "inventory" for p in new):
            for value, what in (
                (draft.income_account_id, "Income account"),
                (draft.expense_account_id, "Cost of goods sold account"),
                (draft.asset_account_id, "Inventory asset account"),
            ):
                _ref(problems, value, known.accounts, what)
            if draft.date is None:
                problems.append("Enter the date the stock was counted.")
        elif new:
            _ref(problems, draft.income_account_id, known.accounts, "Income account")
        for n, part in enumerate(new, start=1):
            if not part.name.strip():
                problems.append(f"Part {n}: enter a name.")
            if part.qty_on_hand < 0:
                problems.append(f"Part {n}: the quantity can't be below 0.")
        return problems

    if draft.date is None:
        problems.append("Enter the date.")
    if isinstance(draft, ExpenseDraft):
        if draft.vendor.id is not None or draft.vendor.create:
            _party(problems, draft.vendor, known.vendors, "supplier")
        _ref(problems, draft.payment_account_id, known.accounts, "Paid from")
        allowed = PAYMENT_TYPES[draft.payment_type]
        account_type = (
            known.account_types.get(draft.payment_account_id) if draft.payment_account_id else None
        )
        if account_type is not None and account_type not in allowed:
            problems.append(
                "Paid from: pick a card account for card payments, else a bank account."
            )
        if not draft.lines:
            problems.append("Add at least one line.")
        _account_lines(problems, draft.lines, known)
    elif isinstance(draft, BillDraft):
        _party(problems, draft.vendor, known.vendors, "supplier")
        if not draft.lines and not draft.item_lines:
            problems.append("Add at least one line.")
        _account_lines(problems, draft.lines, known)
        _item_lines(problems, draft.item_lines, known, first=len(draft.lines) + 1)
    else:
        _party(problems, draft.customer, known.customers, "customer")
        if not draft.item_lines:
            problems.append("Add at least one line.")
        _item_lines(problems, draft.item_lines, known, first=1)
    return problems


def lines_total(draft: ExpenseDraft | BillDraft | InvoiceDraft) -> Decimal:
    total = Decimal("0")
    if isinstance(draft, ExpenseDraft | BillDraft):
        total += sum((line.amount for line in draft.lines), Decimal("0"))
    if isinstance(draft, BillDraft | InvoiceDraft):
        total += sum((line.amount for line in draft.item_lines), Decimal("0"))
    return total


def warnings(
    draft: ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft, known: Known | None = None
) -> list[str]:
    """What looks odd but may be right: shown, never blocking."""
    found: list[str] = []
    if isinstance(draft, InvoiceDraft) and known is not None:
        found += _short_of_stock(draft, known)
    if isinstance(draft, InventoryDraft):
        skipped = sum(1 for p in draft.parts if p.existing_item_id is not None)
        if skipped:
            found.append(f"{skipped} part(s) are already in your catalogue and will be left as is.")
        return found
    if draft.total is not None and draft.tax_inclusive:
        difference = abs(lines_total(draft) - draft.total)
        if difference > TOTAL_TOLERANCE:
            found.append(
                f"The lines add up to {lines_total(draft):.2f}, but the document's total is "
                f"{draft.total:.2f}."
            )
    if draft.date is not None and draft.date > dt.date.today():
        found.append("The date is in the future.")
    return found


def _short_of_stock(draft: InvoiceDraft, known: Known) -> list[str]:
    """Selling more than is on hand. QuickBooks allows it (the count goes below 0), so this
    warns rather than blocks: the parts may have arrived and not been entered yet."""
    selling: dict[UUID, Decimal] = {}
    first_line: dict[UUID, int] = {}
    for n, line in enumerate(draft.item_lines, start=1):
        if line.item_id is not None and line.qty > 0:
            selling[line.item_id] = selling.get(line.item_id, Decimal("0")) + line.qty
            first_line.setdefault(line.item_id, n)
    found = []
    for item_id, qty in selling.items():
        on_hand = known.stock.get(item_id)
        if on_hand is not None and qty > on_hand:
            found.append(
                f"Line {first_line[item_id]}: this sells {qty.normalize():f} but only "
                f"{on_hand.normalize():f} are in stock. QuickBooks will show a count below 0."
            )
    return found


# ---------------------------------------------------------------------------------------------
# QuickBooks records
# ---------------------------------------------------------------------------------------------


def _num(value: Decimal) -> float:
    return float(value)


def _ref_value(known: dict[UUID, str | None], value: UUID | None) -> dict[str, str]:
    qbo_id = known[value] if value is not None else None
    if qbo_id is None:
        raise ValueError("draft not checked")  # check() comes first; this is a programming error
    return {"value": qbo_id}


def _common(draft: ExpenseDraft | BillDraft | InvoiceDraft, known: Known) -> dict[str, Any]:
    body: dict[str, Any] = {"TxnDate": draft.date.isoformat() if draft.date else None}
    if draft.doc_number:
        body["DocNumber"] = draft.doc_number
    if draft.memo:
        body["PrivateNote"] = draft.memo
    if known.uses_tax_codes:
        body["GlobalTaxCalculation"] = "TaxInclusive" if draft.tax_inclusive else "TaxExcluded"
    return body


def _account_line(line: AccountLine, known: Known) -> dict[str, Any]:
    detail: dict[str, Any] = {"AccountRef": _ref_value(known.accounts, line.account_id)}
    if known.uses_tax_codes:
        detail["TaxCodeRef"] = _ref_value(known.tax_codes, line.tax_code_id)
    out: dict[str, Any] = {
        "DetailType": "AccountBasedExpenseLineDetail",
        "Amount": _num(line.amount),
        "AccountBasedExpenseLineDetail": detail,
    }
    if line.description:
        out["Description"] = line.description
    return out


def _item_line(line: ItemLine, known: Known, detail_type: str) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "ItemRef": _ref_value(known.items, line.item_id),
        "Qty": _num(line.qty),
        "UnitPrice": _num(line.unit_price),
    }
    if known.uses_tax_codes:
        detail["TaxCodeRef"] = _ref_value(known.tax_codes, line.tax_code_id)
    out: dict[str, Any] = {
        "DetailType": detail_type,
        "Amount": _num(line.amount),
        detail_type: detail,
    }
    if line.description:
        out["Description"] = line.description
    return out


def payload(
    draft: ExpenseDraft | BillDraft | InvoiceDraft,
    known: Known,
    party_qbo_id: str | None,
) -> tuple[str, dict[str, Any]]:
    """(QuickBooks entity, body). party_qbo_id: the vendor or customer, if any."""
    body = _common(draft, known)
    if isinstance(draft, ExpenseDraft):
        body.update(
            PaymentType=draft.payment_type,
            AccountRef=_ref_value(known.accounts, draft.payment_account_id),
            Line=[_account_line(line, known) for line in draft.lines],
        )
        if party_qbo_id:
            body["EntityRef"] = {"value": party_qbo_id, "type": "Vendor"}
        return "Purchase", body
    if isinstance(draft, BillDraft):
        body.update(
            VendorRef={"value": party_qbo_id},
            Line=[_account_line(line, known) for line in draft.lines]
            + [_item_line(line, known, "ItemBasedExpenseLineDetail") for line in draft.item_lines],
        )
        if draft.due_date:
            body["DueDate"] = draft.due_date.isoformat()
        return "Bill", body
    body.update(
        CustomerRef={"value": party_qbo_id},
        Line=[_item_line(line, known, "SalesItemLineDetail") for line in draft.item_lines],
    )
    if draft.due_date:
        body["DueDate"] = draft.due_date.isoformat()
    return "Invoice", body


ITEM_TYPES = {"inventory": "Inventory", "non_inventory": "NonInventory", "service": "Service"}


def part_payload(draft: InventoryDraft, part: NewPart, known: Known) -> dict[str, Any]:
    body: dict[str, Any] = {
        "Name": part.name.strip(),
        "Type": ITEM_TYPES[part.type],
        "IncomeAccountRef": _ref_value(known.accounts, draft.income_account_id),
    }
    if part.part_number:
        body["Sku"] = part.part_number
    if part.description:
        body["Description"] = part.description
    if part.list_price is not None:
        body["UnitPrice"] = _num(part.list_price)
    if part.unit_cost is not None:
        body["PurchaseCost"] = _num(part.unit_cost)
    if part.type == "inventory":
        body.update(
            TrackQtyOnHand=True,
            QtyOnHand=_num(part.qty_on_hand),
            InvStartDate=draft.date.isoformat() if draft.date else None,
            ExpenseAccountRef=_ref_value(known.accounts, draft.expense_account_id),
            AssetAccountRef=_ref_value(known.accounts, draft.asset_account_id),
        )
    return body
