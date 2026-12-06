"""QuickBooks records to table rows: every field is checked, nothing is trusted."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.quickbooks import mapping

pytestmark = pytest.mark.unit


def ridgeway(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "Id": "58",
        "SyncToken": "3",
        "MetaData": {"LastUpdatedTime": "2026-11-28T10:12:33-08:00"},
        "DisplayName": "  Ridgeway Haulage ",
        "CompanyName": "Ridgeway Haulage Inc.",
        "PrimaryEmailAddr": {"Address": "ap@ridgewayhaul.ca"},
        "PrimaryPhone": {"FreeFormNumber": "(905) 555-0142"},
        "BillAddr": {"City": "Mississauga", "CountrySubDivisionCode": "ON"},
        "Balance": 6120.5,
        "Active": True,
    }
    record.update(overrides)
    return record


class TestCustomer:
    def test_full_record(self) -> None:
        row = mapping.customer(ridgeway())
        assert row == {
            "qbo_id": "58",
            "qbo_sync_token": "3",
            "qbo_updated_at": datetime(
                2026, 11, 28, 10, 12, 33, tzinfo=timezone(timedelta(hours=-8))
            ),
            "display_name": "Ridgeway Haulage",
            "company_name": "Ridgeway Haulage Inc.",
            "email": "ap@ridgewayhaul.ca",
            "phone": "(905) 555-0142",
            "billing_city": "Mississauga",
            "billing_region": "ON",
            "balance": Decimal("6120.50"),
            "active": True,
        }
        assert set(row) == set(mapping.CUSTOMER_COLUMNS)

    def test_bare_minimum(self) -> None:
        row = mapping.customer({"Id": "7", "DisplayName": "Walk-in"})
        assert row is not None
        assert row["balance"] == Decimal("0.00")
        assert row["active"] is True
        assert row["email"] is None and row["billing_city"] is None
        assert row["qbo_updated_at"] is None

    def test_inactive(self) -> None:
        row = mapping.customer(ridgeway(Active=False))
        assert row is not None and row["active"] is False

    @pytest.mark.parametrize(
        "record",
        [
            ridgeway(Id=None),
            ridgeway(Id="   "),
            ridgeway(Id=58),
            ridgeway(DisplayName=""),
            ridgeway(DisplayName=None),
        ],
    )
    def test_skipped_without_id_or_name(self, record: dict[str, Any]) -> None:
        assert mapping.customer(record) is None

    def test_odd_nested_fields(self) -> None:
        row = mapping.customer(ridgeway(PrimaryEmailAddr="x", BillAddr=None, MetaData=[]))
        assert row is not None
        assert row["email"] is None and row["billing_city"] is None
        assert row["qbo_updated_at"] is None


class TestVendor:
    def test_vendor(self) -> None:
        row = mapping.vendor(ridgeway(DisplayName="Fleetline Supply", Balance="2150"))
        assert row is not None
        assert set(row) == set(mapping.VENDOR_COLUMNS)
        assert row["display_name"] == "Fleetline Supply"
        assert row["balance"] == Decimal("2150.00")

    def test_vendor_without_name(self) -> None:
        assert mapping.vendor({"Id": "1"}) is None


class TestItem:
    def test_inventory_part(self) -> None:
        row = mapping.item(
            {
                "Id": "11",
                "SyncToken": "0",
                "Name": "Brake chamber 30/30",
                "Sku": "BC-3030",
                "Description": "Long stroke",
                "Type": "Inventory",
                "UnitPrice": 100,
                "PurchaseCost": "62.125",
                "QtyOnHand": 2,
                "ReorderPoint": 5,
            }
        )
        assert row is not None
        assert set(row) == set(mapping.ITEM_COLUMNS)
        assert row["sku"] == "BC-3030"
        assert row["type"] == "inventory"
        assert row["unit_price"] == Decimal("100.0000")
        assert row["purchase_cost"] == Decimal("62.1250")
        assert row["qty_on_hand"] == Decimal("2.0000")

    @pytest.mark.parametrize(
        ("qbo_type", "ours"),
        [
            ("NonInventory", "non_inventory"),
            ("Service", "service"),
            ("Group", "other"),
            ("Bundle", "other"),
            ("SomethingNew", "other"),
            (None, "other"),
        ],
    )
    def test_types(self, qbo_type: object, ours: str) -> None:
        row = mapping.item({"Id": "1", "Name": "Labour", "Type": qbo_type})
        assert row is not None and row["type"] == ours

    def test_categories_are_skipped(self) -> None:
        assert mapping.item({"Id": "1", "Name": "Brakes", "Type": "Category"}) is None

    def test_item_without_name(self) -> None:
        assert mapping.item({"Id": "1", "Type": "Service"}) is None


class TestFieldChecks:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("  ok ", "ok"),
            ("", None),
            ("   ", None),
            ("a\x00b", "ab"),
            (5, None),
            (None, None),
        ],
    )
    def test_text(self, value: object, expected: str | None) -> None:
        assert mapping.text_value(value) == expected

    def test_text_is_capped(self) -> None:
        assert mapping.text_value("x" * 5000, 10) == "x" * 10

    @pytest.mark.parametrize(
        "value", [None, True, "abc", "NaN", "Infinity", float("inf"), 10**12, "-1e13", [1]]
    )
    def test_bad_numbers(self, value: object) -> None:
        assert mapping.number(value) is None

    def test_numbers_are_rounded(self) -> None:
        assert mapping.number("1.23456") == Decimal("1.2346")
        assert mapping.number(-3) == Decimal("-3.0000")

    @pytest.mark.parametrize("value", [None, 5, "yesterday", "2026-11-28T10:12:33"])
    def test_bad_timestamps(self, value: object) -> None:
        assert mapping.timestamp(value) is None

    def test_timestamp_with_zone(self) -> None:
        assert mapping.timestamp("2026-11-28T18:12:33Z") == datetime(
            2026, 11, 28, 18, 12, 33, tzinfo=UTC
        )

    def test_nested(self) -> None:
        assert mapping.nested({"a": {"b": 1}}, "a", "b") == 1
        assert mapping.nested({"a": 1}, "a", "b") is None
        assert mapping.nested({}, "a") is None
