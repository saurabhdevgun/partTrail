"""Search and look-up endpoints behind the Customers, customer, Part and search-bar screens.

What each role sees (see auth/permissions.py):
- customers' names and contacts: view_customers
- selling prices, invoices and special prices: view_prices
- what a customer owes, balances and sales totals: view_money
- purchase costs and where a part was bought: view_costs
Fields a role may not see come back as null, and filters or sorts on them are refused, so the
screens can use one shape for everyone.
"""

from __future__ import annotations

import csv
import io
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

from app.api.deps import Auth, EngineDep, FullSessionDep, require
from app.auth.permissions import Permission, can
from app.db.session import tenant_transaction
from app.search import customers as cust
from app.search import parts as part_search
from app.search import text as t

router = APIRouter(prefix="/api", tags=["search"])

CustomersDep = Annotated[Auth, Depends(require(Permission.VIEW_CUSTOMERS))]
InventoryDep = Annotated[Auth, Depends(require(Permission.VIEW_INVENTORY))]
PricesDep = Annotated[Auth, Depends(require(Permission.VIEW_PRICES))]
SearchText = Annotated[str | None, Query(max_length=t.MAX_QUERY)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


def _may(auth: Auth, permission: Permission) -> bool:
    return can(auth.session.role, permission)


def _refuse(message: str) -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, message)


# ---------------------------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------------------------


class CustomerOut(BaseModel):
    id: UUID
    display_name: str
    company_name: str | None
    email: str | None
    phone: str | None
    city: str | None
    region: str | None
    active: bool
    last_purchase: date | None
    special_prices: int | None  # view_prices
    owes: Decimal | None  # view_money
    sales_this_year: Decimal | None  # view_money


class CustomerDetailOut(CustomerOut):
    overdue_30: Decimal | None  # view_money: unpaid on invoices more than 30 days past due
    invoices_this_year: int | None  # view_prices
    average_discount_pct: Decimal | None  # view_prices: on parts with a special price
    parts_bought: int


class CustomerCounts(BaseModel):
    all: int
    owes: int | None
    special_prices: int | None
    quiet: int


class CustomerListOut(BaseModel):
    customers: list[CustomerOut]
    total: int
    counts: CustomerCounts


def _customer(auth: Auth, row: dict[str, Any]) -> dict[str, Any]:
    money = _may(auth, Permission.VIEW_MONEY)
    prices = _may(auth, Permission.VIEW_PRICES)
    return {
        "id": row["id"],
        "display_name": row["display_name"],
        "company_name": row["company_name"],
        "email": row["email"],
        "phone": row["phone"],
        "city": row["billing_city"],
        "region": row["billing_region"],
        "active": row["active"],
        "last_purchase": row["last_purchase"],
        "special_prices": row["special_prices"] if prices else None,
        "owes": row["balance"] if money else None,
        "sales_this_year": row["sales_this_year"] if money else None,
    }


@router.get("/customers", response_model=CustomerListOut)
def list_customers(
    auth: CustomersDep,
    engine: EngineDep,
    q: SearchText = None,
    filter: cust.Filter = "all",  # noqa: A002 - the query parameter's public name
    sort: cust.Sort = "relevance",
    include_inactive: bool = False,
    limit: Limit = 50,
    offset: Offset = 0,
) -> CustomerListOut:
    money = _may(auth, Permission.VIEW_MONEY)
    prices = _may(auth, Permission.VIEW_PRICES)
    if (filter == "owes" or sort == "owes") and not money:
        raise _refuse("Your role can't see what customers owe.")
    if filter == "special_prices" and not prices:
        raise _refuse("Your role can't see prices.")
    with tenant_transaction(engine, auth.tenant.id) as conn:
        page = cust.list_customers(
            conn,
            query=q,
            filter_=filter,
            sort=sort,
            limit=limit,
            offset=offset,
            include_inactive=include_inactive,
        )
    return CustomerListOut(
        customers=[CustomerOut(**_customer(auth, row)) for row in page.rows],
        total=page.total,
        counts=CustomerCounts(
            all=page.counts["all"],
            owes=page.counts["owes"] if money else None,
            special_prices=page.counts["special_prices"] if prices else None,
            quiet=page.counts["quiet"],
        ),
    )


EXPORT_MAX = 10_000
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: Any) -> str:
    """A spreadsheet cell as text. Anything a spreadsheet would run as a formula gets a leading
    quote, so a customer named "=HYPERLINK(...)" stays plain text (CSV injection)."""
    if value is None:
        return ""
    if not isinstance(value, str):  # numbers and dates: a minus sign is just a minus sign
        return str(value)
    return "'" + value if value.startswith(_FORMULA) else value


@router.get("/customers/export", response_class=Response)
def export_customers(
    auth: CustomersDep,
    engine: EngineDep,
    q: SearchText = None,
    filter: cust.Filter = "all",  # noqa: A002 - the query parameter's public name
    sort: cust.Sort = "name",
    include_inactive: bool = False,
) -> Response:
    """The customer list as a CSV file for Excel or Google Sheets: the same search and filter
    as the screen, and only the columns this role may see."""
    money = _may(auth, Permission.VIEW_MONEY)
    prices = _may(auth, Permission.VIEW_PRICES)
    if (filter == "owes" or sort == "owes") and not money:
        raise _refuse("Your role can't see what customers owe.")
    if filter == "special_prices" and not prices:
        raise _refuse("Your role can't see prices.")
    with tenant_transaction(engine, auth.tenant.id) as conn:
        page = cust.list_customers(
            conn,
            query=q,
            filter_=filter,
            sort=sort,
            limit=EXPORT_MAX,
            include_inactive=include_inactive,
            counts=False,
        )
    heads = ["Customer", "Company", "Email", "Phone", "City", "Province", "Active", "Last purchase"]
    if prices:
        heads.append("Special prices")
    if money:
        heads += ["Owes you", "Sales this year"]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(heads)
    for row in page.rows:
        c = _customer(auth, row)
        cells = [c["display_name"], c["company_name"], c["email"], c["phone"], c["city"],
                 c["region"], "yes" if c["active"] else "no", c["last_purchase"]]  # fmt: skip
        if prices:
            cells.append(c["special_prices"])
        if money:
            cells += [c["owes"], c["sales_this_year"]]
        writer.writerow([_cell(v) for v in cells])
    return Response(
        "\ufeff" + out.getvalue(),  # the mark tells Excel the file is UTF-8 (accents, etc.)
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="customers.csv"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/customers/{customer_id}", response_model=CustomerDetailOut)
def get_customer(auth: CustomersDep, engine: EngineDep, customer_id: UUID) -> CustomerDetailOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        row = cust.get_customer(conn, customer_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such customer.")
    money = _may(auth, Permission.VIEW_MONEY)
    prices = _may(auth, Permission.VIEW_PRICES)
    return CustomerDetailOut(
        **_customer(auth, row),
        overdue_30=row["overdue_30"] if money else None,
        invoices_this_year=row["invoices_this_year"] if prices else None,
        average_discount_pct=row["avg_discount_pct"] if prices else None,
        parts_bought=row["parts_bought"],
    )


class MatchingLineOut(BaseModel):
    line_num: int
    part_number: str
    qty: Decimal | None
    unit_price: Decimal | None
    amount: Decimal


class InvoiceOut(BaseModel):
    id: UUID
    doc_type: str
    doc_number: str | None
    txn_date: date
    due_date: date | None
    total: Decimal
    currency: str
    status: Literal["paid", "unpaid"] | None  # view_money
    balance: Decimal | None  # view_money
    overdue: bool | None  # view_money
    matching_lines: list[MatchingLineOut] | None  # only with a part filter


class PartRefOut(BaseModel):
    id: UUID
    part_number: str
    name: str


class PartSummaryOut(BaseModel):
    invoices: int
    qty: Decimal
    average_price: Decimal | None
    last_price: Decimal | None = None
    list_price: Decimal | None = None
    diff_from_list_pct: Decimal | None = None
    last_sold_on: date | None = None
    last_doc_number: str | None = None
    last_document_id: UUID | None = None


class PartFilterOut(BaseModel):
    query: str
    parts: list[PartRefOut]  # empty: no part has that number
    summary: PartSummaryOut | None


class InvoiceListOut(BaseModel):
    invoices: list[InvoiceOut]
    total: int
    all_total: int
    part_filter: PartFilterOut | None


def _invoice(row: dict[str, Any], money: bool, today: date) -> InvoiceOut:
    balance: Decimal = row["balance"]
    due: date | None = row["due_date"]
    lines = row.get("matching_lines")
    return InvoiceOut(
        id=row["id"],
        doc_type=row["doc_type"],
        doc_number=row["doc_number"],
        txn_date=row["txn_date"],
        due_date=due,
        total=row["total"],
        currency=row["currency"].strip(),
        status=("unpaid" if balance > 0 else "paid") if money else None,
        balance=balance if money else None,
        overdue=(balance > 0 and due is not None and due < today) if money else None,
        matching_lines=[MatchingLineOut(**line) for line in lines] if lines is not None else None,
    )


@router.get("/customers/{customer_id}/invoices", response_model=InvoiceListOut)
def customer_invoices(
    auth: PricesDep,
    engine: EngineDep,
    customer_id: UUID,
    part: SearchText = None,
    status_: Annotated[cust.Status, Query(alias="status")] = "all",
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> InvoiceListOut:
    """This customer's invoices and sales receipts, newest first. With ?part=BC-3030, only
    those that include that part (typed any way: bc3030, BC 3030), with the matching lines
    and what the customer last paid for it."""
    if not _may(auth, Permission.VIEW_CUSTOMERS):
        raise _refuse("Your role can't see customers.")
    money = _may(auth, Permission.VIEW_MONEY)
    if status_ != "all" and not money:
        raise _refuse("Your role can't see which invoices are paid.")
    part_query = t.clean(part)
    with tenant_transaction(engine, auth.tenant.id) as conn:
        if cust.get_customer(conn, customer_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such customer.")
        part_filter = None
        item_ids = None
        if part_query is not None:
            matched = cust.parts_matching(conn, part_query)
            item_ids = [p["id"] for p in matched]
            summary = cust.part_summary(conn, customer_id, item_ids) if item_ids else None
            part_filter = PartFilterOut(
                query=part_query,
                parts=[PartRefOut(**p) for p in matched],
                summary=_summary(summary) if summary else None,
            )
        page = cust.customer_invoices(
            conn,
            customer_id,
            item_ids=item_ids,
            status=status_,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
        today: date = conn.exec_driver_sql("SELECT current_date").scalar_one()
    return InvoiceListOut(
        invoices=[_invoice(row, money, today) for row in page.rows],
        total=page.total,
        all_total=page.all_total,
        part_filter=part_filter,
    )


class CustomerPartOut(BaseModel):
    id: UUID
    part_number: str
    name: str
    invoices: int
    qty: Decimal
    last_price: Decimal | None
    list_price: Decimal | None
    diff_from_list_pct: Decimal | None
    last_sold_on: date
    last_doc_number: str | None
    last_document_id: UUID


class CustomerPartsOut(BaseModel):
    parts: list[CustomerPartOut]
    total: int


@router.get("/customers/{customer_id}/parts", response_model=CustomerPartsOut)
def customer_parts(
    auth: PricesDep,
    engine: EngineDep,
    customer_id: UUID,
    special: bool = False,
    limit: Limit = 50,
    offset: Offset = 0,
) -> CustomerPartsOut:
    """The parts this customer buys, with the last price they paid. ?special=true: only those
    last sold below the list price (their special prices), biggest discount first."""
    if not _may(auth, Permission.VIEW_CUSTOMERS):
        raise _refuse("Your role can't see customers.")
    with tenant_transaction(engine, auth.tenant.id) as conn:
        if cust.get_customer(conn, customer_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such customer.")
        page = cust.customer_parts(
            conn, customer_id, special_only=special, limit=limit, offset=offset
        )
    return CustomerPartsOut(
        parts=[
            CustomerPartOut(
                id=r["id"],
                part_number=r["part_number"],
                name=r["name"],
                invoices=r["invoices"],
                qty=r["qty"],
                last_price=r["last_price"],
                list_price=r["list_price"],
                diff_from_list_pct=r["diff_pct"],
                last_sold_on=r["last_sold_on"],
                last_doc_number=r["last_doc_number"],
                last_document_id=r["last_document_id"],
            )
            for r in page.rows
        ],
        total=page.total,
    )


class PaymentOut(BaseModel):
    id: UUID
    txn_date: date
    total: Decimal
    currency: str
    method: str | None


class PaymentsOut(BaseModel):
    payments: list[PaymentOut]
    total: int


MoneyDep = Annotated[Auth, Depends(require(Permission.VIEW_MONEY))]


@router.get("/customers/{customer_id}/payments", response_model=PaymentsOut)
def customer_payments(
    auth: MoneyDep, engine: EngineDep, customer_id: UUID, limit: Limit = 50, offset: Offset = 0
) -> PaymentsOut:
    """Payments received from this customer, newest first."""
    if not _may(auth, Permission.VIEW_CUSTOMERS):
        raise _refuse("Your role can't see customers.")
    with tenant_transaction(engine, auth.tenant.id) as conn:
        if cust.get_customer(conn, customer_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such customer.")
        page = cust.customer_payments(conn, customer_id, limit=limit, offset=offset)
    return PaymentsOut(
        payments=[
            PaymentOut(
                id=r["id"],
                txn_date=r["txn_date"],
                total=r["total"],
                currency=r["currency"].strip(),
                method=r["payment_method"],
            )
            for r in page.rows
        ],
        total=page.total,
    )


def _summary(row: dict[str, Any]) -> PartSummaryOut:
    return PartSummaryOut(
        invoices=row["invoices"],
        qty=row["qty"],
        average_price=row["average_price"],
        last_price=row.get("last_price"),
        list_price=row.get("list_price"),
        diff_from_list_pct=row.get("diff_from_list_pct"),
        last_sold_on=row.get("txn_date"),
        last_doc_number=row.get("doc_number"),
        last_document_id=row.get("document_id"),
    )


# ---------------------------------------------------------------------------------------------
# Parts
# ---------------------------------------------------------------------------------------------


class PartOut(BaseModel):
    id: UUID
    part_number: str
    name: str
    description: str | None
    type: str
    active: bool
    qty_on_hand: Decimal | None
    reorder_point: Decimal | None
    low_stock: bool
    list_price: Decimal | None  # view_prices
    purchase_cost: Decimal | None  # view_costs


class LastBoughtOut(BaseModel):
    txn_date: date
    vendor: str | None
    qty: Decimal | None
    unit_cost: Decimal | None


class PriceRangeOut(BaseModel):
    customers: int
    lowest: Decimal | None
    highest: Decimal | None


class PartDetailOut(PartOut):
    last_bought: LastBoughtOut | None  # view_costs
    # view_costs: what it cost on average, weighted by quantity, over the last 12 months
    average_cost: Decimal | None = None
    average_cost_purchases: int | None = None
    customer_prices: PriceRangeOut | None  # view_prices


class PartListOut(BaseModel):
    parts: list[PartOut]
    total: int


def _part(auth: Auth, row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "part_number": row["part_number"],
        "name": row["name"],
        "description": row["description"],
        "type": row["type"],
        "active": row["active"],
        "qty_on_hand": row["qty_on_hand"],
        "reorder_point": row["reorder_point"],
        "low_stock": row["low_stock"],
        "list_price": row["list_price"] if _may(auth, Permission.VIEW_PRICES) else None,
        "purchase_cost": row["purchase_cost"] if _may(auth, Permission.VIEW_COSTS) else None,
    }


@router.get("/parts", response_model=PartListOut)
def list_parts(
    auth: InventoryDep,
    engine: EngineDep,
    q: SearchText = None,
    low_stock: bool = False,
    include_inactive: bool = False,
    include_services: bool = False,
    limit: Limit = 50,
    offset: Offset = 0,
) -> PartListOut:
    """Parts by part number (typed any way) or name, best match first; typos still match."""
    with tenant_transaction(engine, auth.tenant.id) as conn:
        page = part_search.list_parts(
            conn,
            query=q,
            low_stock=low_stock,
            include_inactive=include_inactive,
            include_services=include_services,
            limit=limit,
            offset=offset,
        )
    return PartListOut(parts=[PartOut(**_part(auth, row)) for row in page.rows], total=page.total)


@router.get("/parts/{item_id}", response_model=PartDetailOut)
def get_part(auth: InventoryDep, engine: EngineDep, item_id: UUID) -> PartDetailOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        row = part_search.get_part(conn, item_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such part.")
    costs = _may(auth, Permission.VIEW_COSTS)
    prices = _may(auth, Permission.VIEW_PRICES)
    last = row["last_bought"]
    return PartDetailOut(
        **_part(auth, row),
        last_bought=LastBoughtOut(**last) if last and costs else None,
        average_cost=row["average_cost"] if costs else None,
        average_cost_purchases=row["average_cost_purchases"] if costs else None,
        customer_prices=PriceRangeOut(**row["customer_prices"]) if prices else None,
    )


class CustomerPriceOut(BaseModel):
    customer_id: UUID
    customer_name: str | None
    last_price: Decimal | None
    list_price: Decimal | None
    diff_from_list_pct: Decimal | None
    last_sold_on: date
    doc_number: str | None
    document_id: UUID
    times_bought: int


@router.get("/parts/{item_id}/prices", response_model=list[CustomerPriceOut])
def part_prices(
    auth: PricesDep,
    engine: EngineDep,
    item_id: UUID,
    customer: SearchText = None,
    customer_id: UUID | None = None,
    limit: Limit = 50,
) -> list[CustomerPriceOut]:
    """What each customer last paid for this part ("What did I charge Ridgeway?")."""
    if not _may(auth, Permission.VIEW_CUSTOMERS):
        raise _refuse("Your role can't see customers.")
    with tenant_transaction(engine, auth.tenant.id) as conn:
        if part_search.get_part(conn, item_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such part.")
        rows = part_search.customer_prices(
            conn, item_id, customer=customer, customer_id=customer_id, limit=limit
        )
    return [CustomerPriceOut(**row) for row in rows]


# ---------------------------------------------------------------------------------------------
# The search bar: a few of each, as you type
# ---------------------------------------------------------------------------------------------


class InvoiceHitOut(BaseModel):
    id: UUID
    doc_type: str
    doc_number: str | None
    txn_date: date
    total: Decimal
    customer_id: UUID | None
    customer_name: str | None


class SearchOut(BaseModel):
    parts: list[PartOut]
    customers: list[CustomerOut]
    invoices: list[InvoiceHitOut]


@router.get("/search", response_model=SearchOut)
def search_everything(
    auth: FullSessionDep,
    engine: EngineDep,
    q: Annotated[str, Query(min_length=1, max_length=t.MAX_QUERY)],
    limit: Annotated[int, Query(ge=1, le=10)] = 5,
) -> SearchOut:
    """Parts, customers and invoice numbers matching what was typed, each only if the role may
    see them."""
    query = t.clean(q)
    found = SearchOut(parts=[], customers=[], invoices=[])
    if query is None:
        return found
    with tenant_transaction(engine, auth.tenant.id) as conn:
        if _may(auth, Permission.VIEW_INVENTORY):
            parts = part_search.list_parts(conn, query=query, limit=limit)
            found.parts = [PartOut(**_part(auth, row)) for row in parts.rows]
        if _may(auth, Permission.VIEW_CUSTOMERS):
            customers = cust.list_customers(conn, query=query, limit=limit, counts=False)
            found.customers = [CustomerOut(**_customer(auth, row)) for row in customers.rows]
        if _may(auth, Permission.VIEW_PRICES) and _may(auth, Permission.VIEW_CUSTOMERS):
            invoices = part_search.invoices_by_number(conn, query, limit)
            found.invoices = [InvoiceHitOut(**row) for row in invoices]
    return found
