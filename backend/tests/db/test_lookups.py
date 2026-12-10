"""Customer, invoice and part search, as the screens use them, for every role."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.db.session import tenant_transaction
from tests.fake_intuit import FakeIntuit

from .conftest import SeededTenant
from .helpers import Company, SignedIn, invite_and_join, login_ok, owner_with_2fa
from .test_quickbooks import BASE, connect, intuit, outcome

__all__ = ["intuit"]

pytestmark = pytest.mark.db

TODAY = date.today()


def ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def line(line_id: str, item: str, qty: int, price: int) -> dict[str, Any]:
    return {
        "Id": line_id,
        "DetailType": "SalesItemLineDetail",
        "Amount": qty * price,
        "SalesItemLineDetail": {"ItemRef": {"value": item}, "Qty": qty, "UnitPrice": price},
    }


INVOICES = [
    # id, number, customer, days ago, due in days, total, balance, lines
    ("204", "INV-2041", "58", 8, 22, 1240, 1240, [line("1", "11", 2, 85), line("2", "12", 1, 50)]),
    ("200", "INV-2003", "58", 50, -40, 610, 610, [line("1", "11", 1, 88)]),
    ("190", "INV-1902", "58", 130, -100, 455, 0, [line("1", "13", 1, 70)]),
    ("210", "INV-2016", "61", 20, 10, 92, 0, [line("1", "11", 1, 92)]),
]


def records() -> dict[str, list[Any]]:
    return {
        "Customer": [
            {
                "Id": "58",
                "DisplayName": "Ridgeway Haulage",
                "CompanyName": "Ridgeway Haulage Inc.",
                "PrimaryEmailAddr": {"Address": "ap@ridgewayhaul.ca"},
                "PrimaryPhone": {"FreeFormNumber": "(905) 555-0142"},
                "BillAddr": {"City": "Mississauga", "CountrySubDivisionCode": "ON"},
                "Balance": 1850,
            },
            {
                "Id": "61",
                "DisplayName": "Maple Freight",
                "PrimaryPhone": {"FreeFormNumber": "416-555-0199"},
                "BillAddr": {"City": "Brampton"},
            },
            {"Id": "62", "DisplayName": "Northline Transport"},
            {"Id": "59", "DisplayName": "Old Fleet Co", "Active": False},
        ],
        "Vendor": [{"Id": "5", "DisplayName": "Fleetline Supply"}],
        "Item": [
            {
                "Id": "11",
                "Name": "Brake chamber 30/30",
                "Sku": "BC-3030",
                "Type": "Inventory",
                "UnitPrice": 100,
                "PurchaseCost": 62,
                "QtyOnHand": 2,
                "ReorderPoint": 5,
            },
            {
                "Id": "12",
                "Name": "Air dryer cartridge",
                "Sku": "AD-9",
                "Type": "Inventory",
                "UnitPrice": 50,
                "QtyOnHand": 20,
                "ReorderPoint": 4,
            },
            {
                "Id": "13",
                "Name": "Slack adjuster",
                "Sku": "SL-221",
                "Type": "Inventory",
                "UnitPrice": 70,
                "QtyOnHand": 5,
                "ReorderPoint": 5,
            },
            {"Id": "14", "Name": "Labour", "Type": "Service", "UnitPrice": 95},
        ],
        "Invoice": [
            {
                "Id": qid,
                "DocNumber": number,
                "CustomerRef": {"value": customer},
                "TxnDate": ago(days),
                "DueDate": ago(-due),
                "TotalAmt": total,
                "Balance": balance,
                "Line": lines,
            }
            for qid, number, customer, days, due, total, balance, lines in INVOICES
        ],
        "SalesReceipt": [
            {
                "Id": "1033",
                "DocNumber": "R-1033",
                "TxnDate": ago(3),
                "TotalAmt": 100,
                "Line": [line("1", "11", 1, 100)],
            }
        ],
        "Bill": [
            {
                "Id": "77",
                "TxnDate": ago(18),
                "VendorRef": {"value": "5"},
                "TotalAmt": 620,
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
                    }
                ],
            }
        ],
    }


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


@pytest.fixture
def sales(app: FastAPI, owner: SignedIn, company: Company) -> TestClient:
    return staff(app, owner, company, "sales")


@pytest.fixture
def viewer(app: FastAPI, owner: SignedIn, company: Company) -> TestClient:
    return staff(app, owner, company, "viewer")


def get(client: Any, path: str, **params: Any) -> Any:
    http = client.client if isinstance(client, SignedIn) else client
    r = http.get(path, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def names(body: dict[str, Any], key: str = "customers") -> list[str]:
    return [row["display_name"] for row in body[key]]


def customer_id(company: Company, qbo_id: str) -> str:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        return str(
            conn.execute(
                text("SELECT id FROM customers WHERE qbo_id = :q"), {"q": qbo_id}
            ).scalar_one()
        )


def part_id(company: Company, qbo_id: str) -> str:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        return str(
            conn.execute(text("SELECT id FROM items WHERE qbo_id = :q"), {"q": qbo_id}).scalar_one()
        )


def this_year(*numbers: str) -> Decimal:
    return Decimal(
        sum(
            total
            for _, number, _, days, _, total, _, _ in INVOICES
            if number in numbers and (TODAY - timedelta(days=days)).year == TODAY.year
        )
    )


# ---------------------------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------------------------


def test_customer_list(owner: SignedIn) -> None:
    body = get(owner, "/api/customers")
    assert names(body) == ["Maple Freight", "Northline Transport", "Ridgeway Haulage"]
    assert body["total"] == 3
    assert body["counts"] == {"all": 3, "owes": 1, "special_prices": 2, "quiet": 1}
    ridgeway = body["customers"][2]
    assert ridgeway["owes"] == "1850.00"
    assert ridgeway["special_prices"] == 1
    assert ridgeway["city"] == "Mississauga"
    assert ridgeway["last_purchase"] == ago(8)
    assert Decimal(ridgeway["sales_this_year"]) == this_year("INV-2041", "INV-2003", "INV-1902")


@pytest.mark.parametrize(
    "query",
    [
        "ridge",
        "RIDGEWAY",
        "haulage inc",
        "905 555",
        "9055550142",
        "mississauga",
        "ap@ridge",
        "Ridgway Haulage",
    ],  # the last one is a typo
)
def test_customer_search_finds_by_any_detail(owner: SignedIn, query: str) -> None:
    assert names(get(owner, "/api/customers", q=query))[0] == "Ridgeway Haulage"


def test_customer_search_ranks_name_matches_first(owner: SignedIn) -> None:
    # "55" is in both phone numbers but no names; "ma" starts Maple and is inside nothing else.
    assert names(get(owner, "/api/customers", q="ma"))[0] == "Maple Freight"


@pytest.mark.parametrize("query", ["%", "_", "\\", "zzzz"])
def test_wildcards_are_matched_literally(owner: SignedIn, query: str) -> None:
    body = get(owner, "/api/customers", q=query)
    assert body["customers"] == [] and body["total"] == 0


def test_blank_search_lists_everyone(owner: SignedIn) -> None:
    assert get(owner, "/api/customers", q="   ")["total"] == 3


@pytest.mark.parametrize(
    ("chip", "expected"),
    [
        ("owes", ["Ridgeway Haulage"]),
        ("special_prices", ["Maple Freight", "Ridgeway Haulage"]),
        ("quiet", ["Northline Transport"]),
    ],
)
def test_customer_filters(owner: SignedIn, chip: str, expected: list[str]) -> None:
    assert names(get(owner, "/api/customers", filter=chip)) == expected


def test_customer_sorts(owner: SignedIn) -> None:
    assert names(get(owner, "/api/customers", sort="owes"))[0] == "Ridgeway Haulage"
    assert names(get(owner, "/api/customers", sort="last_purchase")) == [
        "Ridgeway Haulage",
        "Maple Freight",
        "Northline Transport",
    ]
    assert names(get(owner, "/api/customers", sort="name"))[0] == "Maple Freight"


def test_customer_pages(owner: SignedIn) -> None:
    page = get(owner, "/api/customers", limit=1, offset=1)
    assert names(page) == ["Northline Transport"] and page["total"] == 3
    past_the_end = get(owner, "/api/customers", offset=10)
    assert past_the_end["customers"] == [] and past_the_end["total"] == 3
    assert get(owner, "/api/customers", include_inactive="true")["total"] == 4


def test_customer_list_input_is_checked(owner: SignedIn) -> None:
    for params in (
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"filter": "rich"},
        {"q": "x" * 101},
    ):
        assert owner.client.get("/api/customers", params=params).status_code == 422


def test_sales_staff_do_not_see_what_customers_owe(sales: TestClient) -> None:
    body = get(sales, "/api/customers")
    assert {row["owes"] for row in body["customers"]} == {None}
    assert {row["sales_this_year"] for row in body["customers"]} == {None}
    assert body["counts"]["owes"] is None
    assert body["counts"]["special_prices"] == 2
    assert sales.get("/api/customers", params={"filter": "owes"}).status_code == 403
    assert sales.get("/api/customers", params={"sort": "owes"}).status_code == 403


def test_viewers_cannot_see_customers(viewer: TestClient) -> None:
    assert viewer.get("/api/customers").status_code == 403
    assert viewer.get("/api/customers", params={"filter": "special_prices"}).status_code == 403


def test_customer_detail(owner: SignedIn, company: Company, engine: Engine) -> None:
    body = get(owner, f"/api/customers/{customer_id(company, '58')}")
    assert body["display_name"] == "Ridgeway Haulage"
    assert body["overdue_30"] == "610.00"
    assert body["parts_bought"] == 3
    assert body["average_discount_pct"] == "-15.0000000000000000" or Decimal(
        body["average_discount_pct"]
    ) == Decimal("-15")
    expected_count = sum(
        1
        for _, n, c, days, *_ in INVOICES
        if c == "58" and (TODAY - timedelta(days=days)).year == TODAY.year
    )
    assert body["invoices_this_year"] == expected_count


def test_customer_detail_for_sales(sales: TestClient, company: Company, engine: Engine) -> None:
    body = get(sales, f"/api/customers/{customer_id(company, '58')}")
    assert body["owes"] is None and body["overdue_30"] is None
    assert body["average_discount_pct"] is not None


def test_unknown_or_other_company_customer(
    owner: SignedIn, engine: Engine, tenant_b: SeededTenant
) -> None:
    assert owner.client.get(f"/api/customers/{uuid4()}").status_code == 404
    with tenant_transaction(tenant_b.engine, tenant_b.id) as conn:
        theirs = conn.execute(text("SELECT id FROM customers LIMIT 1")).scalar_one()
    assert owner.client.get(f"/api/customers/{theirs}").status_code == 404
    assert owner.client.get(f"/api/customers/{theirs}/invoices").status_code == 404


# ---------------------------------------------------------------------------------------------
# A customer's invoices, filtered by part number
# ---------------------------------------------------------------------------------------------


def invoices_of(client: Any, cid: str, **params: Any) -> Any:
    return get(client, f"/api/customers/{cid}/invoices", **params)


def test_all_invoices_newest_first(owner: SignedIn, company: Company, engine: Engine) -> None:
    body = invoices_of(owner, customer_id(company, "58"))
    assert [i["doc_number"] for i in body["invoices"]] == ["INV-2041", "INV-2003", "INV-1902"]
    assert body["total"] == 3 and body["all_total"] == 3
    assert body["part_filter"] is None
    first, overdue, paid = body["invoices"]
    assert first["status"] == "unpaid" and first["overdue"] is False
    assert overdue["overdue"] is True and overdue["balance"] == "610.00"
    assert paid["status"] == "paid"
    assert first["matching_lines"] is None
    assert first["currency"] == "CAD"


@pytest.mark.parametrize("typed", ["BC-3030", "bc3030", "bc 3030", " Bc-3030 "])
def test_filter_by_part_number(
    owner: SignedIn, company: Company, engine: Engine, typed: str
) -> None:
    body = invoices_of(owner, customer_id(company, "58"), part=typed)
    assert [i["doc_number"] for i in body["invoices"]] == ["INV-2041", "INV-2003"]
    assert body["total"] == 2 and body["all_total"] == 3
    assert body["invoices"][0]["matching_lines"] == [
        {
            "line_num": 1,
            "part_number": "BC-3030",
            "qty": "2.0000",
            "unit_price": "85.0000",
            "amount": "170.00",
        }
    ]
    part_filter = body["part_filter"]
    assert [p["part_number"] for p in part_filter["parts"]] == ["BC-3030"]
    summary = part_filter["summary"]
    assert summary["last_price"] == "85.0000"
    assert summary["list_price"] == "100.0000"
    assert Decimal(summary["diff_from_list_pct"]) == Decimal("-15")
    assert summary["invoices"] == 2
    assert Decimal(summary["qty"]) == 3
    assert Decimal(summary["average_price"]) == Decimal("86.0000")
    assert summary["last_doc_number"] == "INV-2041"
    assert summary["last_sold_on"] == ago(8)


def test_part_the_customer_never_bought(owner: SignedIn, company: Company, engine: Engine) -> None:
    body = invoices_of(owner, customer_id(company, "61"), part="SL-221")
    assert body["invoices"] == [] and body["total"] == 0 and body["all_total"] == 1
    summary = body["part_filter"]["summary"]
    assert summary["invoices"] == 0 and summary["last_price"] is None


@pytest.mark.parametrize("typed", ["ZZ-999", "--"])
def test_part_number_that_does_not_exist(
    owner: SignedIn, company: Company, engine: Engine, typed: str
) -> None:
    body = invoices_of(owner, customer_id(company, "58"), part=typed)
    assert body["invoices"] == []
    assert body["part_filter"]["parts"] == [] and body["part_filter"]["summary"] is None


def test_invoice_status_and_dates(owner: SignedIn, company: Company, engine: Engine) -> None:
    cid = customer_id(company, "58")
    numbers = lambda **p: [i["doc_number"] for i in invoices_of(owner, cid, **p)["invoices"]]  # noqa: E731
    assert numbers(status="unpaid") == ["INV-2041", "INV-2003"]
    assert numbers(status="paid") == ["INV-1902"]
    assert numbers(**{"from": ago(60), "to": ago(10)}) == ["INV-2003"]
    assert numbers(part="bc3030", status="paid") == []
    assert numbers(limit=1, offset=1) == ["INV-2003"]
    past = invoices_of(owner, cid, offset=5)
    assert past["invoices"] == [] and past["total"] == 3


def test_sales_see_invoices_but_not_balances(
    sales: TestClient, company: Company, engine: Engine
) -> None:
    cid = customer_id(company, "58")
    body = invoices_of(sales, cid, part="BC-3030")
    assert body["invoices"][0]["total"] == "1240.00"
    assert body["invoices"][0]["balance"] is None and body["invoices"][0]["status"] is None
    assert body["part_filter"]["summary"]["last_price"] == "85.0000"
    r = sales.get(f"/api/customers/{cid}/invoices", params={"status": "unpaid"})
    assert r.status_code == 403


def test_viewers_cannot_see_invoices(viewer: TestClient, company: Company, engine: Engine) -> None:
    cid = customer_id(company, "58")
    assert viewer.get(f"/api/customers/{cid}/invoices").status_code == 403


# ---------------------------------------------------------------------------------------------
# Parts
# ---------------------------------------------------------------------------------------------


def numbers_of(body: dict[str, Any]) -> list[str]:
    return [p["part_number"] for p in body["parts"]]


@pytest.mark.parametrize(
    ("typed", "first"),
    [
        ("BC-3030", "BC-3030"),
        ("bc 3030", "BC-3030"),
        ("3030", "BC-3030"),
        ("sl", "SL-221"),
        ("brake", "BC-3030"),
        ("dryer", "AD-9"),
        ("Brake chambr", "BC-3030"),  # typo
        ("labour", "Labour"),
    ],
)
def test_part_search(owner: SignedIn, typed: str, first: str) -> None:
    assert numbers_of(get(owner, "/api/parts", q=typed, include_services="true"))[0] == first


def test_exact_part_number_beats_partial(
    owner: SignedIn, intuit: FakeIntuit, company: Company, engine: Engine
) -> None:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        conn.execute(
            text("INSERT INTO items (tenant_id, name, sku) VALUES (:t, 'Chamber kit', 'BC-30301')"),
            {"t": company.tenant_id},
        )
    assert numbers_of(get(owner, "/api/parts", q="bc3030"))[:2] == ["BC-3030", "BC-30301"]
    assert numbers_of(get(owner, "/api/parts", q="bc30301"))[0] == "BC-30301"


def test_part_list(owner: SignedIn) -> None:
    body = get(owner, "/api/parts")
    assert numbers_of(body) == ["AD-9", "BC-3030", "SL-221"]
    assert body["total"] == 3
    bc = body["parts"][1]
    assert bc["low_stock"] is True and bc["list_price"] == "100.0000"
    assert bc["purchase_cost"] == "62.0000"
    assert numbers_of(get(owner, "/api/parts", low_stock="true")) == ["BC-3030", "SL-221"]
    assert get(owner, "/api/parts", q="zzz")["total"] == 0
    assert get(owner, "/api/parts", q="--")["parts"] == []


def test_services_only_on_request(owner: SignedIn) -> None:
    # Labour is a QuickBooks service: not a part, so not in the list, the search bar or a search.
    assert "Labour" not in numbers_of(get(owner, "/api/parts"))
    assert get(owner, "/api/parts", q="labour")["total"] == 0
    assert get(owner, "/api/search", q="labour")["parts"] == []
    body = get(owner, "/api/parts", include_services="true")
    assert numbers_of(body) == ["AD-9", "BC-3030", "Labour", "SL-221"]
    assert body["parts"][2]["type"] == "service"


def test_viewers_see_stock_but_not_prices(viewer: TestClient) -> None:
    part = get(viewer, "/api/parts", q="BC-3030")["parts"][0]
    assert part["qty_on_hand"] == "2.0000"
    assert part["list_price"] is None and part["purchase_cost"] is None


def test_part_detail(
    owner: SignedIn, sales: TestClient, viewer: TestClient, company: Company, engine: Engine
) -> None:
    pid = part_id(company, "11")
    body = get(owner, f"/api/parts/{pid}")
    assert body["last_bought"] == {
        "txn_date": ago(18),
        "vendor": "Fleetline Supply",
        "qty": "10.0000",
        "unit_cost": "62.0000",
    }
    assert body["customer_prices"] == {"customers": 2, "lowest": "85.0000", "highest": "92.0000"}
    assert body["average_cost"] == "62.0000" and body["average_cost_purchases"] == 1
    for_sales = get(sales, f"/api/parts/{pid}")
    assert for_sales["last_bought"] is None and for_sales["purchase_cost"] is None
    assert for_sales["average_cost"] is None and for_sales["average_cost_purchases"] is None
    assert for_sales["customer_prices"]["customers"] == 2
    assert get(viewer, f"/api/parts/{pid}")["customer_prices"] is None
    assert owner.client.get(f"/api/parts/{uuid4()}").status_code == 404
    never_bought = get(owner, f"/api/parts/{part_id(company, '14')}")
    assert never_bought["last_bought"] is None
    assert never_bought["average_cost"] is None and never_bought["average_cost_purchases"] == 0


def test_what_did_i_charge(owner: SignedIn, company: Company, engine: Engine) -> None:
    pid = part_id(company, "11")
    rows = get(owner, f"/api/parts/{pid}/prices")
    assert [(r["customer_name"], r["last_price"], r["times_bought"]) for r in rows] == [
        ("Ridgeway Haulage", "85.0000", 2),
        ("Maple Freight", "92.0000", 1),
    ]
    assert rows[0]["doc_number"] == "INV-2041"
    assert [r["customer_name"] for r in get(owner, f"/api/parts/{pid}/prices", customer="map")] == [
        "Maple Freight"
    ]
    one = get(owner, f"/api/parts/{pid}/prices", customer_id=customer_id(company, "58"))
    assert [r["customer_name"] for r in one] == ["Ridgeway Haulage"]
    assert owner.client.get(f"/api/parts/{uuid4()}/prices").status_code == 404


def test_prices_need_prices_and_customers(
    viewer: TestClient, company: Company, engine: Engine
) -> None:
    pid = part_id(company, "11")
    assert viewer.get(f"/api/parts/{pid}/prices").status_code == 403


def test_prices_need_customers_too(
    owner: SignedIn, company: Company, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import lookups
    from app.auth.permissions import Permission

    real = lookups.can
    monkeypatch.setattr(
        lookups, "can", lambda role, p: p is not Permission.VIEW_CUSTOMERS and real(role, p)
    )
    pid = part_id(company, "11")
    cid = customer_id(company, "58")
    assert owner.client.get(f"/api/parts/{pid}/prices").status_code == 403
    assert owner.client.get(f"/api/customers/{cid}/invoices").status_code == 403
    assert get(owner, "/api/search", q="INV")["invoices"] == []


# ---------------------------------------------------------------------------------------------
# The search bar
# ---------------------------------------------------------------------------------------------


def test_search_bar(owner: SignedIn) -> None:
    body = get(owner, "/api/search", q="ridge")
    assert names(body) == ["Ridgeway Haulage"]
    assert get(owner, "/api/search", q="bc3030")["parts"][0]["part_number"] == "BC-3030"
    invoices = get(owner, "/api/search", q="inv-20")["invoices"]
    assert [i["doc_number"] for i in invoices] == ["INV-2041", "INV-2016", "INV-2003"]
    assert invoices[0]["customer_name"] == "Ridgeway Haulage"
    assert get(owner, "/api/search", q="r-10")["invoices"][0]["doc_number"] == "R-1033"
    assert len(get(owner, "/api/search", q="inv", limit=1)["invoices"]) == 1


def test_search_bar_respects_roles(viewer: TestClient) -> None:
    body = get(viewer, "/api/search", q="ridge")
    assert body["customers"] == [] and body["invoices"] == []
    assert get(viewer, "/api/search", q="bc")["parts"][0]["list_price"] is None


def test_search_bar_input(owner: SignedIn) -> None:
    assert owner.client.get("/api/search", params={"q": ""}).status_code == 422
    assert owner.client.get("/api/search").status_code == 422
    assert get(owner, "/api/search", q="   ") == {"parts": [], "customers": [], "invoices": []}


def test_search_needs_sign_in(app: FastAPI, company: Company) -> None:
    from .helpers import client_for

    anonymous = client_for(app, company.slug)
    for path in ("/api/search?q=x", "/api/customers", "/api/parts"):
        assert anonymous.get(path).status_code == 401


def test_a_role_without_prices(
    owner: SignedIn, company: Company, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import lookups
    from app.auth.permissions import Permission

    real = lookups.can
    monkeypatch.setattr(
        lookups, "can", lambda role, p: p is not Permission.VIEW_PRICES and real(role, p)
    )
    assert (
        owner.client.get("/api/customers", params={"filter": "special_prices"}).status_code == 403
    )
    body = get(owner, "/api/customers")
    assert body["counts"]["special_prices"] is None
    assert {row["special_prices"] for row in body["customers"]} == {None}
    detail = get(owner, f"/api/customers/{customer_id(company, '58')}")
    assert detail["average_discount_pct"] is None and detail["invoices_this_year"] is None


def test_inactive_parts_on_request(owner: SignedIn, company: Company, engine: Engine) -> None:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        conn.execute(text("UPDATE items SET active = false WHERE qbo_id = '12'"))
    assert "AD-9" not in numbers_of(get(owner, "/api/parts"))
    assert "AD-9" in numbers_of(get(owner, "/api/parts", include_inactive="true"))


def test_search_bar_without_inventory(owner: SignedIn, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api import lookups
    from app.auth.permissions import Permission

    real = lookups.can
    monkeypatch.setattr(
        lookups, "can", lambda role, p: p is not Permission.VIEW_INVENTORY and real(role, p)
    )
    body = get(owner, "/api/search", q="ridge")
    assert body["parts"] == [] and names(body) == ["Ridgeway Haulage"]
