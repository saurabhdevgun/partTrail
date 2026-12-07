"""Turn QuickBooks records into rows for our tables.

Pure functions with no database or network, so every odd case is easy to test. QuickBooks data
is typed by whoever keyed it in years ago, so nothing here trusts a field: text is trimmed and
length-capped, numbers must be finite and fit the column, and a record without an id or a name
is skipped instead of failing the whole import.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

Row = dict[str, Any]

NAME_MAX = 500
TEXT_MAX = 1000
EMAIL_MAX = 320
PHONE_MAX = 50
SHORT_MAX = 100
MONEY_LIMIT = Decimal(10) ** 12  # numeric(14, 2) and numeric(14, 4) both hold less than this
_CENTS = Decimal("0.01")
_TEN_THOUSANDTHS = Decimal("0.0001")

ITEM_TYPES = {
    "Inventory": "inventory",
    "NonInventory": "non_inventory",
    "Service": "service",
    "Group": "other",
    "Bundle": "other",
}
# QuickBooks "Category" items are folders for organising parts, not things you can sell.
SKIPPED_ITEM_TYPES = frozenset({"Category"})

CUSTOMER_COLUMNS = (
    "qbo_id",
    "qbo_sync_token",
    "qbo_updated_at",
    "display_name",
    "company_name",
    "email",
    "phone",
    "billing_city",
    "billing_region",
    "balance",
    "active",
)
VENDOR_COLUMNS = (
    "qbo_id",
    "qbo_sync_token",
    "qbo_updated_at",
    "display_name",
    "company_name",
    "email",
    "phone",
    "balance",
    "active",
)
ACCOUNT_COLUMNS = (
    "qbo_id",
    "qbo_sync_token",
    "qbo_updated_at",
    "name",
    "fully_qualified_name",
    "account_type",
    "account_sub_type",
    "classification",
    "currency",
    "active",
)
TAX_CODE_COLUMNS = (
    "qbo_id",
    "qbo_sync_token",
    "qbo_updated_at",
    "name",
    "description",
    "taxable",
    "active",
)
ITEM_COLUMNS = (
    "qbo_id",
    "qbo_sync_token",
    "qbo_updated_at",
    "name",
    "sku",
    "description",
    "type",
    "unit_price",
    "purchase_cost",
    "qty_on_hand",
    "reorder_point",
    "active",
)


def text_value(value: Any, limit: int = TEXT_MAX) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.replace("\x00", "").strip()
    return cleaned[:limit] or None


def number(value: Any, places: Decimal = _TEN_THOUSANDTHS) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    if not parsed.is_finite() or abs(parsed) >= MONEY_LIMIT:
        return None
    return parsed.quantize(places)


def timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def nested(record: dict[str, Any], *keys: str) -> Any:
    current: Any = record
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _ids(record: dict[str, Any]) -> Row | None:
    qbo_id = text_value(record.get("Id"), SHORT_MAX)
    if qbo_id is None:
        return None
    return {
        "qbo_id": qbo_id,
        "qbo_sync_token": text_value(record.get("SyncToken"), SHORT_MAX),
        "qbo_updated_at": timestamp(nested(record, "MetaData", "LastUpdatedTime")),
    }


def _common(record: dict[str, Any]) -> Row | None:
    row = _ids(record)
    if row is not None:
        row["active"] = record.get("Active") is not False
    return row


def _contact(record: dict[str, Any]) -> Row | None:
    row = _common(record)
    name = text_value(record.get("DisplayName"), NAME_MAX)
    if row is None or name is None:
        return None
    row.update(
        display_name=name,
        company_name=text_value(record.get("CompanyName"), NAME_MAX),
        email=text_value(nested(record, "PrimaryEmailAddr", "Address"), EMAIL_MAX),
        phone=text_value(nested(record, "PrimaryPhone", "FreeFormNumber"), PHONE_MAX),
        balance=number(record.get("Balance"), _CENTS) or Decimal("0.00"),
    )
    return row


def customer(record: dict[str, Any]) -> Row | None:
    row = _contact(record)
    if row is None:
        return None
    row.update(
        billing_city=text_value(nested(record, "BillAddr", "City"), SHORT_MAX),
        billing_region=text_value(nested(record, "BillAddr", "CountrySubDivisionCode"), SHORT_MAX),
    )
    return row


def vendor(record: dict[str, Any]) -> Row | None:
    return _contact(record)


def item(record: dict[str, Any]) -> Row | None:
    kind = record.get("Type")
    if kind in SKIPPED_ITEM_TYPES:
        return None
    row = _common(record)
    name = text_value(record.get("Name"), NAME_MAX)
    if row is None or name is None:
        return None
    row.update(
        name=name,
        sku=text_value(record.get("Sku"), SHORT_MAX),
        description=text_value(record.get("Description")),
        type=ITEM_TYPES.get(kind, "other") if isinstance(kind, str) else "other",
        unit_price=number(record.get("UnitPrice")),
        purchase_cost=number(record.get("PurchaseCost")),
        qty_on_hand=number(record.get("QtyOnHand")),
        reorder_point=number(record.get("ReorderPoint")),
    )
    return row


def account(record: dict[str, Any]) -> Row | None:
    row = _common(record)
    name = text_value(record.get("Name"), NAME_MAX)
    if row is None or name is None:
        return None
    code = nested(record, "CurrencyRef", "value")
    row.update(
        name=name,
        fully_qualified_name=text_value(record.get("FullyQualifiedName"), NAME_MAX),
        account_type=text_value(record.get("AccountType"), SHORT_MAX),
        account_sub_type=text_value(record.get("AccountSubType"), SHORT_MAX),
        classification=text_value(record.get("Classification"), SHORT_MAX),
        currency=code if isinstance(code, str) and _CURRENCY_RE.fullmatch(code) else None,
    )
    return row


def tax_code(record: dict[str, Any]) -> Row | None:
    row = _common(record)
    name = text_value(record.get("Name"), NAME_MAX)
    if row is None or name is None:
        return None
    taxable = record.get("Taxable")
    row.update(
        name=name,
        description=text_value(record.get("Description")),
        taxable=taxable if isinstance(taxable, bool) else None,
    )
    return row


# ---------------------------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------------------------

_CURRENCY_RE = re.compile(r"[A-Z]{3}")
_RATE_PLACES = Decimal("0.00000001")
RATE_LIMIT = Decimal(10) ** 10  # numeric(18, 8)

# Keys ending in _qbo_id are QuickBooks references; the importer swaps them for our row ids.
SALES_DOC_COLUMNS = (
    "qbo_id",
    "qbo_sync_token",
    "qbo_updated_at",
    "doc_type",
    "doc_number",
    "customer_id",
    "txn_date",
    "due_date",
    "total",
    "tax_total",
    "balance",
    "currency",
    "exchange_rate",
    "memo",
)
SALES_LINE_COLUMNS = (
    "qbo_line_id",
    "line_num",
    "item_id",
    "description",
    "qty",
    "unit_price",
    "amount",
    "tax_code",
)
PURCHASE_DOC_COLUMNS = (
    "qbo_id",
    "qbo_sync_token",
    "qbo_updated_at",
    "doc_type",
    "doc_number",
    "vendor_id",
    "payee_name",
    "payment_method",
    "txn_date",
    "due_date",
    "total",
    "tax_total",
    "balance",
    "currency",
    "exchange_rate",
    "memo",
)
PURCHASE_LINE_COLUMNS = (
    "qbo_line_id",
    "line_num",
    "item_id",
    "account_name",
    "description",
    "qty",
    "unit_cost",
    "amount",
)
PAYMENT_COLUMNS = (
    "qbo_id",
    "qbo_sync_token",
    "qbo_updated_at",
    "payment_type",
    "customer_id",
    "vendor_id",
    "txn_date",
    "total",
    "currency",
    "exchange_rate",
    "payment_method",
    "memo",
)


def day(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def money(value: Any) -> Decimal:
    return number(value, _CENTS) or Decimal("0.00")


def reference(record: dict[str, Any], key: str) -> str | None:
    return text_value(nested(record, key, "value"), SHORT_MAX)


def currency(record: dict[str, Any]) -> str | None:
    """None when QuickBooks leaves it out; the importer then uses the company's home currency."""
    code = nested(record, "CurrencyRef", "value")
    if isinstance(code, str) and _CURRENCY_RE.fullmatch(code):
        return code
    return None


def exchange_rate(record: dict[str, Any]) -> Decimal:
    rate = number(record.get("ExchangeRate"), _RATE_PLACES)
    if rate is None or rate <= 0 or rate >= RATE_LIMIT:
        return Decimal(1)
    return rate


def _lines(record: dict[str, Any]) -> list[dict[str, Any]]:
    lines = record.get("Line")
    return [line for line in lines if isinstance(line, dict)] if isinstance(lines, list) else []


def _transaction(record: dict[str, Any]) -> Row | None:
    row = _ids(record)
    txn_date = day(record.get("TxnDate"))
    if row is None or txn_date is None:
        return None
    row.update(
        txn_date=txn_date,
        total=money(record.get("TotalAmt")),
        currency=currency(record),
        exchange_rate=exchange_rate(record),
        memo=text_value(record.get("PrivateNote")),
    )
    return row


def _sales_item_line(line: dict[str, Any]) -> Row:
    detail = line.get("SalesItemLineDetail")
    detail = detail if isinstance(detail, dict) else {}
    return {
        "qbo_line_id": text_value(line.get("Id"), SHORT_MAX),
        "item_qbo_id": reference(detail, "ItemRef"),
        "description": text_value(line.get("Description")),
        "qty": number(detail.get("Qty")),
        "unit_price": number(detail.get("UnitPrice")),
        "amount": money(line.get("Amount")),
        "tax_code": reference(detail, "TaxCodeRef"),
    }


def sales_lines(record: dict[str, Any]) -> list[Row]:
    """Part lines (bundles opened up) and discounts; subtotal and text-only lines are dropped."""
    rows: list[Row] = []
    for line in _lines(record):
        kind = line.get("DetailType")
        if kind == "SalesItemLineDetail":
            rows.append(_sales_item_line(line))
        elif kind == "GroupLineDetail":
            group = line.get("GroupLineDetail")
            rows.extend(
                _sales_item_line(sub)
                for sub in _lines(group if isinstance(group, dict) else {})
                if sub.get("DetailType") == "SalesItemLineDetail"
            )
        elif kind == "DiscountLineDetail":
            rows.append(
                {
                    "qbo_line_id": text_value(line.get("Id"), SHORT_MAX),
                    "item_qbo_id": None,
                    "description": text_value(line.get("Description")) or "Discount",
                    "qty": None,
                    "unit_price": None,
                    "amount": -abs(money(line.get("Amount"))),
                    "tax_code": None,
                }
            )
    for number_, row in enumerate(rows, start=1):
        row["line_num"] = number_
    return rows


def sales_document(record: dict[str, Any], doc_type: str) -> Row | None:
    row = _transaction(record)
    if row is None:
        return None
    if doc_type == "invoice":
        balance = money(record.get("Balance"))
    elif doc_type == "credit_memo":
        balance = money(record.get("RemainingCredit"))
    else:  # a sales receipt is paid on the spot
        balance = Decimal("0.00")
    row.update(
        doc_type=doc_type,
        doc_number=text_value(record.get("DocNumber"), SHORT_MAX),
        customer_qbo_id=reference(record, "CustomerRef"),
        due_date=day(record.get("DueDate")),
        tax_total=money(nested(record, "TxnTaxDetail", "TotalTax")),
        balance=balance,
        lines=sales_lines(record),
    )
    return row


def purchase_lines(record: dict[str, Any], sign: int = 1) -> list[Row]:
    rows: list[Row] = []
    for line in _lines(record):
        kind = line.get("DetailType")
        detail = line.get(kind) if isinstance(kind, str) else None
        if not isinstance(detail, dict):
            continue
        if kind == "ItemBasedExpenseLineDetail":
            item_qbo_id, account = reference(detail, "ItemRef"), None
            qty, cost = number(detail.get("Qty")), number(detail.get("UnitPrice"))
        elif kind == "AccountBasedExpenseLineDetail":
            item_qbo_id = None
            account = text_value(nested(detail, "AccountRef", "name"), NAME_MAX)
            qty = cost = None
        else:
            continue
        rows.append(
            {
                "qbo_line_id": text_value(line.get("Id"), SHORT_MAX),
                "line_num": len(rows) + 1,
                "item_qbo_id": item_qbo_id,
                "account_name": account,
                "description": text_value(line.get("Description")),
                "qty": qty,
                "unit_cost": cost,
                "amount": money(line.get("Amount")) * sign,
            }
        )
    return rows


PAYMENT_METHODS = {"Cash": "cash", "Check": "cheque", "CreditCard": "credit_card"}


def purchase_document(record: dict[str, Any], doc_type: str) -> Row | None:
    row = _transaction(record)
    if row is None:
        return None
    sign = 1
    if doc_type == "expense":
        # QuickBooks "Purchase": paid at once by cash, cheque or card, to anyone.
        payee = record.get("EntityRef")
        payee = payee if isinstance(payee, dict) else {}
        vendor_qbo_id = (
            text_value(payee.get("value"), SHORT_MAX) if payee.get("type") == "Vendor" else None
        )
        payee_name = text_value(payee.get("name"), NAME_MAX)
        kind = record.get("PaymentType")
        method = PAYMENT_METHODS.get(kind) if isinstance(kind, str) else None
        balance = Decimal("0.00")
        if record.get("Credit") is True:  # a card refund: money coming back
            sign = -1
            row["total"] = -row["total"]
    else:
        vendor_qbo_id = reference(record, "VendorRef")
        payee_name = text_value(nested(record, "VendorRef", "name"), NAME_MAX)
        method = None
        balance = money(record.get("Balance"))
    row.update(
        doc_type=doc_type,
        doc_number=text_value(record.get("DocNumber"), SHORT_MAX),
        vendor_qbo_id=vendor_qbo_id,
        payee_name=payee_name,
        payment_method=method,
        due_date=day(record.get("DueDate")),
        tax_total=money(nested(record, "TxnTaxDetail", "TotalTax")) * sign,
        balance=balance,
        lines=purchase_lines(record, sign),
    )
    return row


def payment(record: dict[str, Any], payment_type: str) -> Row | None:
    row = _transaction(record)
    if row is None:
        return None
    if payment_type == "customer_payment":
        customer_qbo_id = reference(record, "CustomerRef")
        vendor_qbo_id = None
        method = text_value(nested(record, "PaymentMethodRef", "name"), SHORT_MAX)
    else:
        customer_qbo_id = None
        vendor_qbo_id = reference(record, "VendorRef")
        kind = record.get("PayType")
        method = PAYMENT_METHODS.get(kind) if isinstance(kind, str) else None
    row.update(
        payment_type=payment_type,
        customer_qbo_id=customer_qbo_id,
        vendor_qbo_id=vendor_qbo_id,
        payment_method=method,
    )
    return row
