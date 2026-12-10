"""A customer's page beyond invoices: the parts they buy, their special prices, their payments."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fake_intuit import FakeIntuit

from .helpers import Company, SignedIn, owner_with_2fa
from .test_lookups import ago, customer_id, get, intuit, records, staff
from .test_quickbooks import BASE, connect, outcome

__all__ = ["intuit"]
pytestmark = pytest.mark.db


@pytest.fixture
def owner(app: FastAPI, company: Company, intuit: FakeIntuit) -> SignedIn:
    data = records()
    data["Payment"] = [
        {"Id": "501", "CustomerRef": {"value": "58"}, "TxnDate": ago(40), "TotalAmt": 455,
         "PaymentMethodRef": {"name": "Cheque"}},
        {"Id": "502", "CustomerRef": {"value": "58"}, "TxnDate": ago(5), "TotalAmt": 610},
        {"Id": "503", "CustomerRef": {"value": "61"}, "TxnDate": ago(5), "TotalAmt": 92},
    ]  # fmt: skip
    intuit.companies[intuit.realm]["records"] = data
    signed_in = owner_with_2fa(company)
    assert outcome(connect(app, signed_in, intuit)) == {"connected": "1"}
    assert signed_in.client.post(f"{BASE}/import", headers=signed_in.headers).status_code == 202
    return signed_in


def parts_of(client: Any, cid: str, **params: Any) -> Any:
    return get(client, f"/api/customers/{cid}/parts", **params)


def test_parts_bought_newest_first_with_last_price(owner: SignedIn, company: Company) -> None:
    body = parts_of(owner, customer_id(company, "58"))
    assert body["total"] == 3
    rows = {p["part_number"]: p for p in body["parts"]}
    assert [p["part_number"] for p in body["parts"]] == ["AD-9", "BC-3030", "SL-221"]
    bc = rows["BC-3030"]
    assert bc["invoices"] == 2 and float(bc["qty"]) == 3
    assert float(bc["last_price"]) == 85 and float(bc["list_price"]) == 100
    assert float(bc["diff_from_list_pct"]) == -15 and bc["last_doc_number"] == "INV-2041"
    assert float(rows["AD-9"]["diff_from_list_pct"]) == 0


def test_special_prices_are_the_parts_last_sold_below_list(
    owner: SignedIn, company: Company
) -> None:
    body = parts_of(owner, customer_id(company, "58"), special="true")
    assert body["total"] == 1 and body["parts"][0]["part_number"] == "BC-3030"
    maple = parts_of(owner, customer_id(company, "61"), special="true")
    assert [p["last_price"] for p in maple["parts"]] == ["92.0000"]  # BC-3030 below 100
    assert parts_of(owner, customer_id(company, "62"), special="true") == {"parts": [], "total": 0}


def test_parts_page(owner: SignedIn, company: Company) -> None:
    cid = customer_id(company, "58")
    assert [p["part_number"] for p in parts_of(owner, cid, limit=1, offset=1)["parts"]] == [
        "BC-3030"
    ]


def test_payments_newest_first(owner: SignedIn, company: Company) -> None:
    body = get(owner, f"/api/customers/{customer_id(company, '58')}/payments")
    assert body["total"] == 2
    assert [float(p["total"]) for p in body["payments"]] == [610, 455]
    assert body["payments"][1]["method"] == "Cheque" and body["payments"][0]["method"] is None
    assert body["payments"][0]["currency"] == "CAD"


def test_who_sees_what(app: FastAPI, owner: SignedIn, company: Company) -> None:
    cid = customer_id(company, "58")
    sales: TestClient = staff(app, owner, company, "sales")
    assert sales.get(f"/api/customers/{cid}/parts").status_code == 200  # prices: yes
    assert sales.get(f"/api/customers/{cid}/payments").status_code == 403  # money: no
    viewer: TestClient = staff(app, owner, company, "viewer")
    assert viewer.get(f"/api/customers/{cid}/parts").status_code == 403


@pytest.mark.parametrize("tab", ["parts", "payments"])
def test_unknown_customer(owner: SignedIn, tab: str) -> None:
    r = owner.client.get(f"/api/customers/{uuid4()}/{tab}")
    assert r.status_code == 404


def test_these_need_customers_too(
    owner: SignedIn, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import lookups
    from app.auth.permissions import Permission

    real = lookups.can
    monkeypatch.setattr(
        lookups, "can", lambda role, p: p is not Permission.VIEW_CUSTOMERS and real(role, p)
    )
    cid = customer_id(company, "58")
    assert owner.client.get(f"/api/customers/{cid}/parts").status_code == 403
    assert owner.client.get(f"/api/customers/{cid}/payments").status_code == 403


# ---------------------------------------------------------------------------------------------
# Export list
# ---------------------------------------------------------------------------------------------


def csv_rows(response: Any) -> list[list[str]]:
    import csv
    import io

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="customers.csv"'
    assert response.text.startswith("﻿")
    return list(csv.reader(io.StringIO(response.text.lstrip("﻿"))))


def test_export_has_every_column_an_owner_may_see(owner: SignedIn) -> None:
    rows = csv_rows(owner.client.get("/api/customers/export"))
    assert rows[0][-3:] == ["Special prices", "Owes you", "Sales this year"]
    names = [r[0] for r in rows[1:]]
    assert names == ["Maple Freight", "Northline Transport", "Ridgeway Haulage"]  # by name
    ridgeway = rows[3]
    assert ridgeway[1:6] == [
        "Ridgeway Haulage Inc.", "ap@ridgewayhaul.ca", "(905) 555-0142", "Mississauga", "ON"
    ]  # fmt: skip
    assert ridgeway[6] == "yes" and ridgeway[8] == "1" and ridgeway[9] == "1850.00"


def test_export_follows_the_search_and_filter(owner: SignedIn) -> None:
    rows = csv_rows(owner.client.get("/api/customers/export", params={"filter": "owes"}))
    assert [r[0] for r in rows[1:]] == ["Ridgeway Haulage"]
    rows = csv_rows(owner.client.get("/api/customers/export", params={"q": "maple"}))
    assert [r[0] for r in rows[1:]] == ["Maple Freight"]
    rows = csv_rows(owner.client.get("/api/customers/export", params={"include_inactive": "true"}))
    assert "Old Fleet Co" in [r[0] for r in rows[1:]]


def test_sales_exports_without_money(app: FastAPI, owner: SignedIn, company: Company) -> None:
    sales: TestClient = staff(app, owner, company, "sales")
    rows = csv_rows(sales.get("/api/customers/export"))
    assert rows[0][-1] == "Special prices" and "Owes you" not in rows[0]
    assert sales.get("/api/customers/export", params={"filter": "owes"}).status_code == 403
    assert sales.get("/api/customers/export", params={"sort": "owes"}).status_code == 403
    viewer: TestClient = staff(app, owner, company, "viewer")
    assert viewer.get("/api/customers/export").status_code == 403


def test_export_never_writes_a_formula(
    owner: SignedIn, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.lookups import _cell

    assert _cell('=HYPERLINK("http://x")') == '\'=HYPERLINK("http://x")'
    assert _cell("@SUM(A1)") == "'@SUM(A1)" and _cell("+1 905") == "'+1 905"
    assert _cell(None) == "" and _cell("Plain") == "Plain"
    from decimal import Decimal

    assert _cell(Decimal("-15.00")) == "-15.00"  # numbers keep their minus sign


def test_export_special_prices_need_prices(
    owner: SignedIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import lookups
    from app.auth.permissions import Permission

    real = lookups.can
    monkeypatch.setattr(
        lookups, "can", lambda role, p: p is not Permission.VIEW_PRICES and real(role, p)
    )
    r = owner.client.get("/api/customers/export", params={"filter": "special_prices"})
    assert r.status_code == 403
    heads = csv_rows(owner.client.get("/api/customers/export"))[0]
    assert "Special prices" not in heads and heads[-1] == "Sales this year"
