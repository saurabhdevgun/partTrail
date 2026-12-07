"""QuickBooks records to table rows: every field is checked, nothing is trusted."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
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


# ---------------------------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------------------------


def invoice(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "Id": "204",
        "SyncToken": "1",
        "DocNumber": "INV-2041",
        "TxnDate": "2026-11-28",
        "DueDate": "2026-12-28",
        "CustomerRef": {"value": "58", "name": "Ridgeway Haulage"},
        "TotalAmt": 1240,
        "Balance": 1240,
        "TxnTaxDetail": {"TotalTax": 142.66},
        "CurrencyRef": {"value": "CAD"},
        "PrivateNote": "Called in by Mike",
        "Line": [
            {
                "Id": "1",
                "DetailType": "SalesItemLineDetail",
                "Amount": 170,
                "Description": "Brake chamber",
                "SalesItemLineDetail": {
                    "ItemRef": {"value": "11"},
                    "Qty": 2,
                    "UnitPrice": 85,
                    "TaxCodeRef": {"value": "HST"},
                },
            },
            {"DetailType": "SubTotalLineDetail", "Amount": 170},
            {
                "Id": "2",
                "DetailType": "GroupLineDetail",
                "GroupLineDetail": {
                    "Line": [
                        {
                            "Id": "3",
                            "DetailType": "SalesItemLineDetail",
                            "Amount": 40,
                            "SalesItemLineDetail": {"ItemRef": {"value": "12"}, "Qty": 1},
                        },
                        {"DetailType": "DescriptionOnly", "Description": "note"},
                        "junk",
                    ]
                },
            },
            {"Id": "4", "DetailType": "DiscountLineDetail", "Amount": 10},
            {"DetailType": "DescriptionOnly", "Description": "Thanks!"},
            "junk",
        ],
    }
    record.update(overrides)
    return record


class TestSalesDocument:
    def test_invoice(self) -> None:
        row = mapping.sales_document(invoice(), "invoice")
        assert row is not None
        lines = row.pop("lines")
        assert set(row) == (set(mapping.SALES_DOC_COLUMNS) - {"customer_id"}) | {"customer_qbo_id"}
        assert row["doc_number"] == "INV-2041"
        assert row["customer_qbo_id"] == "58"
        assert row["txn_date"] == date(2026, 11, 28)
        assert row["due_date"] == date(2026, 12, 28)
        assert row["total"] == Decimal("1240.00")
        assert row["tax_total"] == Decimal("142.66")
        assert row["balance"] == Decimal("1240.00")
        assert row["currency"] == "CAD"
        assert row["exchange_rate"] == Decimal(1)
        assert row["memo"] == "Called in by Mike"

        assert [(x["line_num"], x["item_qbo_id"], x["amount"]) for x in lines] == [
            (1, "11", Decimal("170.00")),
            (2, "12", Decimal("40.00")),
            (3, None, Decimal("-10.00")),
        ]
        assert lines[0]["qty"] == Decimal("2.0000")
        assert lines[0]["unit_price"] == Decimal("85.0000")
        assert lines[0]["tax_code"] == "HST"
        assert lines[2]["description"] == "Discount"
        for line in lines:
            assert set(line) == (set(mapping.SALES_LINE_COLUMNS) - {"item_id"}) | {"item_qbo_id"}

    def test_sales_receipt_is_paid(self) -> None:
        row = mapping.sales_document(invoice(Balance=99), "sales_receipt")
        assert row is not None and row["balance"] == Decimal("0.00")

    def test_credit_memo_uses_remaining_credit(self) -> None:
        row = mapping.sales_document(invoice(RemainingCredit=25), "credit_memo")
        assert row is not None and row["balance"] == Decimal("25.00")

    @pytest.mark.parametrize("txn_date", [None, "", "28/11/2026", 20261128])
    def test_skipped_without_a_date(self, txn_date: object) -> None:
        assert mapping.sales_document(invoice(TxnDate=txn_date), "invoice") is None

    def test_skipped_without_id(self) -> None:
        assert mapping.sales_document(invoice(Id=None), "invoice") is None

    def test_minimal(self) -> None:
        row = mapping.sales_document({"Id": "1", "TxnDate": "2026-01-02"}, "invoice")
        assert row is not None
        assert row["lines"] == []
        assert row["customer_qbo_id"] is None
        assert row["currency"] is None  # the importer fills in the home currency
        assert row["total"] == Decimal("0.00")

    def test_odd_lines(self) -> None:
        row = mapping.sales_document(
            invoice(
                Line=[
                    {"DetailType": "SalesItemLineDetail", "SalesItemLineDetail": "x"},
                    {"DetailType": "GroupLineDetail", "GroupLineDetail": None},
                    {"DetailType": "GroupLineDetail", "GroupLineDetail": {"Line": "x"}},
                ]
            ),
            "invoice",
        )
        assert row is not None
        assert [(x["item_qbo_id"], x["amount"]) for x in row["lines"]] == [(None, Decimal("0.00"))]

    def test_lines_not_a_list(self) -> None:
        row = mapping.sales_document(invoice(Line={"oops": 1}), "invoice")
        assert row is not None and row["lines"] == []


class TestCurrency:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ({"value": "USD"}, "USD"),
            ({"value": "usd"}, None),
            ({"value": "DOLLARS"}, None),
            ("USD", None),
            (None, None),
        ],
    )
    def test_currency(self, value: object, expected: str | None) -> None:
        assert mapping.currency({"CurrencyRef": value}) == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (1.3654, Decimal("1.36540000")),
            (None, Decimal(1)),
            (0, Decimal(1)),
            (-2, Decimal(1)),
            (10**10, Decimal(1)),
            ("x", Decimal(1)),
        ],
    )
    def test_exchange_rate(self, value: object, expected: Decimal) -> None:
        assert mapping.exchange_rate({"ExchangeRate": value}) == expected


def bill(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "Id": "77",
        "TxnDate": "2026-11-18",
        "DueDate": "2026-12-03",
        "DocNumber": "FL-8812",
        "VendorRef": {"value": "5", "name": "Fleetline Supply"},
        "TotalAmt": 2150,
        "Balance": 2150,
        "Line": [
            {
                "Id": "1",
                "DetailType": "ItemBasedExpenseLineDetail",
                "Amount": 620,
                "ItemBasedExpenseLineDetail": {
                    "ItemRef": {"value": "11"},
                    "Qty": 10,
                    "UnitPrice": 62,
                },
            },
            {
                "Id": "2",
                "DetailType": "AccountBasedExpenseLineDetail",
                "Amount": 30,
                "Description": "Freight",
                "AccountBasedExpenseLineDetail": {"AccountRef": {"value": "9", "name": "Freight"}},
            },
            {"DetailType": "TaxLineDetail", "TaxLineDetail": {}},
            {"DetailType": "ItemBasedExpenseLineDetail"},
            {"DetailType": None},
        ],
    }
    record.update(overrides)
    return record


class TestPurchaseDocument:
    def test_bill(self) -> None:
        row = mapping.purchase_document(bill(), "bill")
        assert row is not None
        lines = row.pop("lines")
        assert set(row) == (set(mapping.PURCHASE_DOC_COLUMNS) - {"vendor_id"}) | {"vendor_qbo_id"}
        assert row["vendor_qbo_id"] == "5"
        assert row["payee_name"] == "Fleetline Supply"
        assert row["payment_method"] is None
        assert row["balance"] == Decimal("2150.00")
        assert row["due_date"] == date(2026, 12, 3)
        assert [(x["line_num"], x["item_qbo_id"], x["account_name"]) for x in lines] == [
            (1, "11", None),
            (2, None, "Freight"),
        ]
        assert lines[0]["unit_cost"] == Decimal("62.0000")
        assert lines[1]["qty"] is None
        for line in lines:
            assert set(line) == (set(mapping.PURCHASE_LINE_COLUMNS) - {"item_id"}) | {"item_qbo_id"}

    def test_vendor_credit(self) -> None:
        row = mapping.purchase_document(bill(Balance=50), "vendor_credit")
        assert row is not None and row["balance"] == Decimal("50.00")

    def test_expense_paid_by_card(self) -> None:
        row = mapping.purchase_document(
            bill(
                EntityRef={"value": "5", "type": "Vendor", "name": "Petro-Canada"},
                PaymentType="CreditCard",
                TotalAmt=269.62,
                TxnTaxDetail={"TotalTax": 31.02},
            ),
            "expense",
        )
        assert row is not None
        assert row["vendor_qbo_id"] == "5"
        assert row["payee_name"] == "Petro-Canada"
        assert row["payment_method"] == "credit_card"
        assert row["balance"] == Decimal("0.00")
        assert row["total"] == Decimal("269.62")
        assert row["tax_total"] == Decimal("31.02")

    def test_expense_to_someone_who_is_not_a_vendor(self) -> None:
        row = mapping.purchase_document(
            bill(EntityRef={"value": "3", "type": "Employee", "name": "Dev"}, PaymentType="Cash"),
            "expense",
        )
        assert row is not None
        assert row["vendor_qbo_id"] is None
        assert row["payee_name"] == "Dev"
        assert row["payment_method"] == "cash"

    def test_expense_with_odd_payee(self) -> None:
        row = mapping.purchase_document(bill(EntityRef="x", PaymentType=7), "expense")
        assert row is not None
        assert row["vendor_qbo_id"] is None and row["payment_method"] is None

    def test_card_refund_is_negative(self) -> None:
        row = mapping.purchase_document(
            bill(Credit=True, PaymentType="CreditCard", TxnTaxDetail={"TotalTax": 3}), "expense"
        )
        assert row is not None
        assert row["total"] == Decimal("-2150.00")
        assert row["tax_total"] == Decimal("-3.00")
        assert [x["amount"] for x in row["lines"]] == [Decimal("-620.00"), Decimal("-30.00")]

    def test_skipped_without_a_date(self) -> None:
        assert mapping.purchase_document(bill(TxnDate=None), "bill") is None


class TestPayment:
    def test_customer_payment(self) -> None:
        row = mapping.payment(
            {
                "Id": "300",
                "TxnDate": "2026-12-01",
                "CustomerRef": {"value": "58"},
                "TotalAmt": 610,
                "PaymentMethodRef": {"value": "2", "name": "E-transfer"},
            },
            "customer_payment",
        )
        assert row is not None
        assert set(row) == (set(mapping.PAYMENT_COLUMNS) - {"customer_id", "vendor_id"}) | {
            "customer_qbo_id",
            "vendor_qbo_id",
        }
        assert row["customer_qbo_id"] == "58" and row["vendor_qbo_id"] is None
        assert row["payment_method"] == "E-transfer"
        assert row["total"] == Decimal("610.00")

    @pytest.mark.parametrize(
        ("pay_type", "method"), [("Check", "cheque"), ("CreditCard", "credit_card"), (None, None)]
    )
    def test_bill_payment(self, pay_type: object, method: str | None) -> None:
        row = mapping.payment(
            {"Id": "9", "TxnDate": "2026-12-02", "VendorRef": {"value": "5"}, "PayType": pay_type},
            "bill_payment",
        )
        assert row is not None
        assert row["vendor_qbo_id"] == "5" and row["customer_qbo_id"] is None
        assert row["payment_method"] == method

    def test_skipped_without_a_date(self) -> None:
        assert mapping.payment({"Id": "9"}, "customer_payment") is None


@pytest.mark.parametrize("value", ["2026-02-30", "soon", None, 3])
def test_bad_days(value: object) -> None:
    assert mapping.day(value) is None


def test_accounts_and_tax_codes() -> None:
    account = mapping.account(
        {
            "Id": "71",
            "Name": "Fuel",
            "FullyQualifiedName": "Vehicle:Fuel",
            "AccountType": "Expense",
            "AccountSubType": "Auto",
            "Classification": "Expense",
            "CurrencyRef": {"value": "CAD"},
            "Active": True,
        }
    )
    assert account is not None
    assert (account["name"], account["fully_qualified_name"], account["currency"]) == (
        "Fuel",
        "Vehicle:Fuel",
        "CAD",
    )
    assert (
        mapping.account({"Id": "1", "Name": "X", "CurrencyRef": {"value": "cad"}})["currency"]
        is None
    )
    assert mapping.account({"Id": "1"}) is None
    assert mapping.account({"Name": "No id"}) is None
    tax = mapping.tax_code({"Id": "13", "Name": "HST ON", "Taxable": True})
    assert tax is not None and tax["taxable"] is True and tax["active"] is True
    assert mapping.tax_code({"Id": "2", "Name": "Exempt", "Taxable": "yes"})["taxable"] is None
    assert mapping.tax_code({"Id": "2"}) is None
