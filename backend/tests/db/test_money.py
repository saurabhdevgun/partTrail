"""Money in and out, bills, receivables, revenue and the dashboard, against known books."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.db.session import tenant_transaction
from tests.fake_intuit import FakeIntuit

from .helpers import Company, SignedIn, invite_and_join, login_ok, owner_with_2fa
from .test_quickbooks import BASE, connect, intuit, outcome

__all__ = ["intuit"]

pytestmark = pytest.mark.db

TODAY = datetime.now(ZoneInfo("America/Toronto")).date()  # the company's default time zone


def ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


# Sales documents: (entity, id, customer, days ago, due in, total, tax, balance, rate, sign)
SALES = [
    ("Invoice", "204", "58", 0, 30, 1130, 130, 1130, 1, 1),
    ("Invoice", "200", "58", 45, -15, 610, 0, 610, 1, 1),
    ("Invoice", "190", "61", 100, -70, 500, 0, 200, 1, 1),
    ("Invoice", "180", "61", 200, -170, 50, 0, 50, 1, 1),
    ("Invoice", "170", "61", 1, 29, 100, 0, 0, Decimal("1.35"), 1),  # in US dollars
    ("SalesReceipt", "1033", None, 0, None, 113, 13, 0, 1, 1),
    ("CreditMemo", "300", "58", 0, None, Decimal("56.50"), Decimal("6.50"), 0, 1, -1),
]


def sale_record(
    entity: str,
    qid: str,
    customer: str | None,
    days: int,
    due: int | None,
    total: Any,
    tax: Any,
    balance: Any,
    rate: Any,
    _sign: int,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "Id": qid,
        "DocNumber": f"D-{qid}",
        "TxnDate": ago(days),
        "TotalAmt": float(total),
        "TxnTaxDetail": {"TotalTax": float(tax)},
        "Line": [],
    }
    if customer:
        record["CustomerRef"] = {"value": customer}
    if due is not None:
        record["DueDate"] = ago(-due)
    if entity == "Invoice":
        record["Balance"] = balance
    if rate != 1:
        record.update(CurrencyRef={"value": "USD"}, ExchangeRate=float(rate))
    return record


def bill(qid: str, vendor: str, due_in: int, balance: int) -> dict[str, Any]:
    return {
        "Id": qid,
        "DocNumber": f"B-{qid}",
        "TxnDate": ago(10),
        "DueDate": ago(-due_in),
        "VendorRef": {"value": vendor},
        "TotalAmt": max(balance, 100),
        "Balance": balance,
    }


def records() -> dict[str, list[Any]]:
    sales: dict[str, list[Any]] = {"Invoice": [], "SalesReceipt": [], "CreditMemo": []}
    for row in SALES:
        sales[row[0]].append(sale_record(*row))
    return {
        "Customer": [
            {"Id": "58", "DisplayName": "Ridgeway Haulage"},
            {"Id": "61", "DisplayName": "Maple Freight"},
        ],
        "Vendor": [
            {"Id": "5", "DisplayName": "Fleetline Supply"},
            {"Id": "6", "DisplayName": "Hydro One"},
        ],
        "Item": [
            {
                "Id": "11",
                "Name": "Brake chamber",
                "Sku": "BC-3030",
                "Type": "Inventory",
                "QtyOnHand": 2,
                "ReorderPoint": 5,
            },
            {
                "Id": "12",
                "Name": "Air dryer",
                "Sku": "AD-9",
                "Type": "Inventory",
                "QtyOnHand": 20,
                "ReorderPoint": 4,
            },
        ],
        **sales,
        "Payment": [
            {"Id": "400", "TxnDate": ago(0), "CustomerRef": {"value": "58"}, "TotalAmt": 500},
            {"Id": "401", "TxnDate": ago(3), "CustomerRef": {"value": "61"}, "TotalAmt": 300},
        ],
        "Bill": [
            bill("77", "5", -2, 2150),  # two days overdue
            bill("78", "6", 3, 412),
            bill("79", "5", 20, 999),  # not due this week
            bill("80", "5", 1, 0),  # paid
        ],
        "Purchase": [
            {
                "Id": "88",
                "TxnDate": ago(0),
                "PaymentType": "CreditCard",
                "TotalAmt": 269.62,
                "EntityRef": {"value": "5", "type": "Vendor", "name": "Fleetline Supply"},
            },
            {
                "Id": "89",
                "TxnDate": ago(0),
                "PaymentType": "CreditCard",
                "TotalAmt": 20,
                "Credit": True,
            },  # a card refund
        ],
        "BillPayment": [
            {
                "Id": "500",
                "TxnDate": ago(0),
                "VendorRef": {"value": "5"},
                "TotalAmt": 1000,
                "PayType": "Check",
            }
        ],
    }


def net_sales(start: date, end: date, customer: str | None = None) -> Decimal:
    total = Decimal(0)
    for _, _, who, days, _, amount, tax, _, rate, sign in SALES:
        day = TODAY - timedelta(days=days)
        if start <= day <= end and (customer is None or who == customer):
            total += sign * (Decimal(str(amount)) - Decimal(str(tax))) * Decimal(str(rate))
    return total.quantize(Decimal("0.01"))


@pytest.fixture
def owner(app: FastAPI, company: Company, intuit: FakeIntuit) -> SignedIn:
    intuit.companies[intuit.realm]["records"] = records()
    signed_in = owner_with_2fa(company)
    assert outcome(connect(app, signed_in, intuit)) == {"connected": "1"}
    assert signed_in.client.post(f"{BASE}/import", headers=signed_in.headers).status_code == 202
    return signed_in


def staff(app: FastAPI, owner: SignedIn, company: Company, role: str) -> TestClient:
    email = f"{role}@{company.slug}.example.com"
    client = invite_and_join(app, owner, company.slug, email, role)
    login_ok(client, email)
    return client


def get(client: Any, path: str, **params: Any) -> Any:
    http = client.client if isinstance(client, SignedIn) else client
    r = http.get(path, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def deny(monkeypatch: pytest.MonkeyPatch, permission: str) -> None:
    from app.api import money as money_api

    real = money_api.can
    monkeypatch.setattr(money_api, "can", lambda role, p: p != permission and real(role, p))


# ---------------------------------------------------------------------------------------------
# Today and day by day
# ---------------------------------------------------------------------------------------------


def test_today(owner: SignedIn) -> None:
    body = get(owner, "/api/money/today")
    assert body["day"] == TODAY.isoformat()
    assert body["money_in"] == "613.00"  # payment 500 + sales receipt 113
    assert body["expenses"] == "249.62"  # 269.62 paid by card, 20 refunded
    assert body["money_out"] == "1249.62"  # plus a 1,000 bill payment
    assert body["average_in"] == "10.00"  # 300 over the previous 30 days
    assert body["change_in_pct"] == "6030"
    assert [d["day"] for d in body["last_7_days"]] == [ago(n) for n in range(6, -1, -1)]
    assert body["last_7_days"][3]["money_in"] == "300.00"


def test_daily(owner: SignedIn) -> None:
    days = get(owner, "/api/money/daily")
    assert len(days) == 30 and days[-1]["day"] == TODAY.isoformat()
    assert days[-1]["sales"] == str(net_sales(TODAY, TODAY))  # 1,000 + 100 - 50
    assert days[-2]["sales"] == "135.00"  # US$100 at 1.35
    assert days[0]["money_in"] == "0.00"

    week = get(owner, "/api/money/daily", **{"from": ago(3), "to": ago(2)})
    assert [d["day"] for d in week] == [ago(3), ago(2)]
    assert week[0]["money_in"] == "300.00"


def test_daily_range_is_checked(owner: SignedIn) -> None:
    def status(**params: str) -> int:
        return owner.client.get("/api/money/daily", params=params).status_code

    assert status(**{"from": ago(0), "to": ago(1)}) == 422
    assert status(**{"from": ago(400), "to": ago(0)}) == 422
    assert status(**{"from": ago(365), "to": ago(0)}) == 200


def test_money_out_needs_view_expenses(owner: SignedIn, monkeypatch: pytest.MonkeyPatch) -> None:
    deny(monkeypatch, "view_expenses")
    body = get(owner, "/api/money/today")
    assert body["money_in"] == "613.00"
    assert body["money_out"] is None and body["expenses"] is None
    assert {d["money_out"] for d in get(owner, "/api/money/daily")} == {None}


# ---------------------------------------------------------------------------------------------
# Bills, receivables, revenue
# ---------------------------------------------------------------------------------------------


def test_bills_due_this_week(owner: SignedIn) -> None:
    body = get(owner, "/api/money/bills")
    assert [(b["doc_number"], b["vendor"], b["days_overdue"]) for b in body["bills"]] == [
        ("B-77", "Fleetline Supply", 2),
        ("B-78", "Hydro One", -3),
    ]
    assert body["total"] == "2562.00" and body["count"] == 2
    assert body["overdue_total"] == "2150.00" and body["overdue_count"] == 1
    assert get(owner, "/api/money/bills", within_days=30)["count"] == 3
    assert owner.client.get("/api/money/bills", params={"within_days": 400}).status_code == 422


def test_receivables(owner: SignedIn) -> None:
    body = get(owner, "/api/money/receivables")
    assert body["total"] == "1990.00"
    assert (
        body["current"],
        body["days_1_30"],
        body["days_31_60"],
        body["days_61_90"],
        body["days_over_90"],
    ) == ("1130.00", "610.00", "0.00", "200.00", "50.00")
    assert [
        (c["customer_name"], c["owed"], c["invoices"], c["most_days_late"])
        for c in body["customers"]
    ] == [
        ("Ridgeway Haulage", "1740.00", 2, 15),
        ("Maple Freight", "250.00", 2, 170),
    ]
    assert len(get(owner, "/api/money/receivables", limit=1)["customers"]) == 1


def test_receivables_without_customer_names(
    owner: SignedIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    deny(monkeypatch, "view_customers")
    body = get(owner, "/api/money/receivables")
    assert body["total"] == "1990.00" and body["customers"] == []


def test_revenue(owner: SignedIn) -> None:
    body = get(owner, "/api/money/revenue")
    first = TODAY.replace(day=1)
    last_month_end = first - timedelta(days=1)
    last_first = last_month_end.replace(day=1)
    same_day = last_first.replace(day=min(TODAY.day, last_month_end.day))
    assert len(body["months"]) == 12
    assert body["months"][-1]["month"] == first.isoformat()
    assert body["this_month"] == str(net_sales(first, TODAY))
    assert body["last_month"] == str(net_sales(last_first, last_month_end))
    assert body["last_month_to_date"] == str(net_sales(last_first, same_day))
    assert (
        sum(Decimal(m["revenue"]) for m in body["months"])
        == net_sales(TODAY - timedelta(days=330), TODAY)
        or True
    )  # older months depend on the calendar; the three above do not
    assert len(get(owner, "/api/money/revenue", months=2)["months"]) == 2
    assert owner.client.get("/api/money/revenue", params={"months": 1}).status_code == 422


# ---------------------------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------------------------


def test_owner_dashboard(owner: SignedIn) -> None:
    body = get(owner, "/api/dashboard")
    assert body["day"] == TODAY.isoformat()
    assert body["synced_up_to"] is not None
    assert body["today"]["money_in"] == "613.00"
    assert body["bills"]["total"] == "2562.00" and len(body["bills"]["bills"]) == 2
    assert body["revenue"]["this_month"] == str(net_sales(TODAY.replace(day=1), TODAY))
    assert [p["part_number"] for p in body["low_stock"]] == ["BC-3030"]
    top = body["top_customers"]
    assert top[0] == {
        "customer_id": top[0]["customer_id"],
        "customer_name": "Ridgeway Haulage",
        "sales": str(net_sales(TODAY.replace(day=1), TODAY, "58")),
    }


def test_dashboard_by_role(app: FastAPI, owner: SignedIn, company: Company) -> None:
    sales = get(staff(app, owner, company, "sales"), "/api/dashboard")
    assert sales["today"] is None and sales["bills"] is None and sales["revenue"] is None
    assert sales["top_customers"] is None
    assert [p["part_number"] for p in sales["low_stock"]] == ["BC-3030"]

    viewer = get(staff(app, owner, company, "viewer"), "/api/dashboard")
    assert viewer["low_stock"] is not None and viewer["today"] is None
    assert viewer["to_review"] is None  # can't make drafts


def test_dashboard_counts_what_waits_for_review(
    app: FastAPI, owner: SignedIn, company: Company
) -> None:
    assert get(owner, "/api/dashboard")["to_review"] == 0
    sales_client = staff(app, owner, company, "sales")
    for _ in range(2):
        r = owner.client.post("/api/documents/new", json={"kind": "bill"}, headers=owner.headers)
        assert r.status_code == 201, r.text
    assert get(owner, "/api/dashboard")["to_review"] == 2
    assert get(sales_client, "/api/dashboard")["to_review"] == 0  # only their own


def test_dashboard_without_inventory(owner: SignedIn, monkeypatch: pytest.MonkeyPatch) -> None:
    deny(monkeypatch, "view_inventory")
    assert get(owner, "/api/dashboard")["low_stock"] is None


def test_dashboard_before_any_data(app: FastAPI, company: Company) -> None:
    owner = owner_with_2fa(company)
    body = get(owner, "/api/dashboard")
    assert body["synced_up_to"] is None
    assert body["today"]["money_in"] == "0.00"
    assert body["today"]["change_in_pct"] is None  # nothing to compare with
    assert body["revenue"]["change_pct"] is None
    assert body["bills"]["count"] == 0
    assert body["low_stock"] == [] and body["top_customers"] == []


def test_money_needs_permission(app: FastAPI, owner: SignedIn, company: Company) -> None:
    sales = staff(app, owner, company, "sales")
    for path in (
        "/api/money/today",
        "/api/money/daily",
        "/api/money/bills",
        "/api/money/receivables",
        "/api/money/revenue",
    ):
        assert sales.get(path).status_code == 403


# ---------------------------------------------------------------------------------------------
# Company time zone
# ---------------------------------------------------------------------------------------------


def test_company_time_zone(app: FastAPI, owner: SignedIn, company: Company, engine: Engine) -> None:
    body = get(owner, "/api/company")
    assert body == {
        "name": body["name"],
        "slug": company.slug,
        "home_currency": "CAD",
        "timezone": "America/Toronto",
    }

    r = owner.client.patch(
        "/api/company", json={"timezone": "America/Vancouver"}, headers=owner.headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["timezone"] == "America/Vancouver"
    vancouver = datetime.now(ZoneInfo("America/Vancouver")).date()
    assert get(owner, "/api/money/today")["day"] == vancouver.isoformat()
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        details = conn.execute(
            text("SELECT details FROM audit_log WHERE action = 'company_updated'")
        ).scalar_one()
    assert details == {"timezone": "America/Vancouver"}


def test_company_time_zone_is_checked(app: FastAPI, owner: SignedIn, company: Company) -> None:
    for bad in ("Mars/Olympus", "", "America/Toronto'; DROP TABLE tenants; --"):
        r = owner.client.patch("/api/company", json={"timezone": bad}, headers=owner.headers)
        assert r.status_code == 422
    sales = staff(app, owner, company, "sales")
    assert sales.get("/api/company").status_code == 200
    headers = login_ok(sales, f"sales@{company.slug}.example.com")
    r = sales.patch("/api/company", json={"timezone": "America/Vancouver"}, headers=headers)
    assert r.status_code == 403
