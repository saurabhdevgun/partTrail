"""Turn QuickBooks records into rows for our tables.

Pure functions with no database or network, so every odd case is easy to test. QuickBooks data
is typed by whoever keyed it in years ago, so nothing here trusts a field: text is trimmed and
length-capped, numbers must be finite and fit the column, and a record without an id or a name
is skipped instead of failing the whole import.
"""

from __future__ import annotations

from datetime import datetime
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


def _common(record: dict[str, Any]) -> Row | None:
    qbo_id = text_value(record.get("Id"), SHORT_MAX)
    if qbo_id is None:
        return None
    return {
        "qbo_id": qbo_id,
        "qbo_sync_token": text_value(record.get("SyncToken"), SHORT_MAX),
        "qbo_updated_at": timestamp(nested(record, "MetaData", "LastUpdatedTime")),
        "active": record.get("Active") is not False,
    }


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
