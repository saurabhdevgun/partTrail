"""Money and dashboard endpoints, and the company settings they depend on.

What each role sees (see auth/permissions.py):
- money in, revenue and who owes what: view_money
- money out, expenses and bills: view_expenses
- low stock: view_inventory; top customers: view_money and view_customers
The dashboard returns null for any panel a role may not see.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy import Connection, text

from app.api.deps import Auth, EngineDep, FullSessionDep, client_ip, require
from app.auth import service
from app.auth.permissions import Permission, can
from app.db.session import tenant_transaction
from app.quickbooks import importer
from app.reports import money
from app.search import parts as part_search

router = APIRouter(prefix="/api", tags=["money"])

MoneyDep = Annotated[Auth, Depends(require(Permission.VIEW_MONEY))]
ExpensesDep = Annotated[Auth, Depends(require(Permission.VIEW_EXPENSES))]
OwnerDep = Annotated[Auth, Depends(require(Permission.MANAGE_COMPANY))]
MAX_DAYS = 366
DASHBOARD_LIST = 5


def _may(auth: Auth, permission: Permission) -> bool:
    return can(auth.session.role, permission)


# ---------------------------------------------------------------------------------------------
# Day by day
# ---------------------------------------------------------------------------------------------


class DayOut(BaseModel):
    day: date
    money_in: Decimal
    money_out: Decimal | None  # view_expenses
    expenses: Decimal | None  # view_expenses
    sales: Decimal


def _day(row: money.Day, expenses: bool) -> DayOut:
    return DayOut(
        day=row.day,
        money_in=row.money_in,
        money_out=row.money_out if expenses else None,
        expenses=row.expenses if expenses else None,
        sales=row.sales,
    )


@router.get("/money/daily", response_model=list[DayOut])
def daily(
    auth: MoneyDep,
    engine: EngineDep,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
) -> list[DayOut]:
    """Money in, money out, expenses and sales for each day (default: the last 30 days)."""
    with tenant_transaction(engine, auth.tenant.id) as conn:
        end = date_to or money.today(conn)
        start = date_from or end - timedelta(days=29)
        if start > end:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "'from' is after 'to'.")
        if (end - start).days >= MAX_DAYS:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, f"At most {MAX_DAYS} days at a time."
            )
        rows = money.daily(conn, start, end)
    expenses = _may(auth, Permission.VIEW_EXPENSES)
    return [_day(row, expenses) for row in rows]


class TodayOut(BaseModel):
    day: date
    money_in: Decimal
    money_out: Decimal | None  # view_expenses
    expenses: Decimal | None  # view_expenses
    average_in: Decimal
    change_in_pct: Decimal | None  # today vs the 30-day average
    last_7_days: list[DayOut]


def _today(auth: Auth, conn: Connection) -> TodayOut:
    found = money.today_summary(conn)
    expenses = _may(auth, Permission.VIEW_EXPENSES)
    return TodayOut(
        day=found.day,
        money_in=found.money_in,
        money_out=found.money_out if expenses else None,
        expenses=found.expenses if expenses else None,
        average_in=found.average_in,
        change_in_pct=money.percent_change(found.money_in, found.average_in),
        last_7_days=[_day(row, expenses) for row in found.last_7_days],
    )


@router.get("/money/today", response_model=TodayOut)
def today(auth: MoneyDep, engine: EngineDep) -> TodayOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        return _today(auth, conn)


# ---------------------------------------------------------------------------------------------
# Bills, receivables, revenue
# ---------------------------------------------------------------------------------------------


class BillOut(BaseModel):
    id: UUID
    doc_number: str | None
    vendor: str | None
    vendor_id: UUID | None
    txn_date: date
    due_date: date | None
    balance: Decimal
    currency: str
    days_overdue: int  # negative: due in that many days


class BillsOut(BaseModel):
    day: date
    within_days: int
    total: Decimal
    count: int
    overdue_total: Decimal
    overdue_count: int
    bills: list[BillOut]


def _bills(found: money.Bills, limit: int | None = None) -> BillsOut:
    rows = found.bills[:limit] if limit else found.bills
    return BillsOut(
        day=found.day,
        within_days=found.within_days,
        total=found.total,
        count=len(found.bills),
        overdue_total=found.overdue_total,
        overdue_count=found.overdue_count,
        bills=[BillOut(**{**row, "currency": row["currency"].strip()}) for row in rows],
    )


@router.get("/money/bills", response_model=BillsOut)
def bills(
    auth: ExpensesDep,
    engine: EngineDep,
    within_days: Annotated[int, Query(ge=0, le=365)] = 7,
) -> BillsOut:
    """Unpaid bills that are overdue or due within the next few days, soonest first."""
    with tenant_transaction(engine, auth.tenant.id) as conn:
        return _bills(money.bills_due(conn, within_days))


class OwedByOut(BaseModel):
    customer_id: UUID | None
    customer_name: str | None
    owed: Decimal
    invoices: int
    most_days_late: int


class ReceivablesOut(BaseModel):
    day: date
    total: Decimal
    current: Decimal
    days_1_30: Decimal
    days_31_60: Decimal
    days_61_90: Decimal
    days_over_90: Decimal
    customers: list[OwedByOut]


@router.get("/money/receivables", response_model=ReceivablesOut)
def receivables(
    auth: MoneyDep,
    engine: EngineDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ReceivablesOut:
    """Who owes money, by how late it is."""
    with tenant_transaction(engine, auth.tenant.id) as conn:
        found = money.receivables(conn, limit)
    customers = found.customers if _may(auth, Permission.VIEW_CUSTOMERS) else []
    return ReceivablesOut(
        day=found.day,
        total=found.total,
        **found.buckets,
        customers=[OwedByOut(**row) for row in customers],
    )


class MonthOut(BaseModel):
    month: date
    revenue: Decimal
    invoices: int


class RevenueOut(BaseModel):
    day: date
    this_month: Decimal
    last_month_to_date: Decimal
    last_month: Decimal
    change_pct: Decimal | None
    months: list[MonthOut]


def _revenue(found: money.Revenue) -> RevenueOut:
    return RevenueOut(
        day=found.day,
        this_month=found.this_month,
        last_month_to_date=found.last_month_to_date,
        last_month=found.last_month,
        change_pct=found.change_pct,
        months=[MonthOut(**row) for row in found.months],
    )


@router.get("/money/revenue", response_model=RevenueOut)
def revenue(
    auth: MoneyDep,
    engine: EngineDep,
    months: Annotated[int, Query(ge=2, le=36)] = 12,
) -> RevenueOut:
    """Revenue before tax for each month; this month compared with last month to date."""
    with tenant_transaction(engine, auth.tenant.id) as conn:
        return _revenue(money.revenue(conn, months))


# ---------------------------------------------------------------------------------------------
# The home dashboard: everything the role may see, in one call
# ---------------------------------------------------------------------------------------------


class LowStockOut(BaseModel):
    id: UUID
    part_number: str
    name: str
    qty_on_hand: Decimal | None
    reorder_point: Decimal | None


class TopCustomerOut(BaseModel):
    customer_id: UUID
    customer_name: str
    sales: Decimal


class DashboardOut(BaseModel):
    day: date
    synced_up_to: datetime | None
    today: TodayOut | None
    bills: BillsOut | None
    revenue: RevenueOut | None
    low_stock: list[LowStockOut] | None
    top_customers: list[TopCustomerOut] | None
    # upload_documents: uploads and typed entries waiting for someone to check and send
    # (this person's own, unless they may see everyone's)
    to_review: int | None = None


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(auth: FullSessionDep, engine: EngineDep) -> DashboardOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        day = money.today(conn)
        synced = conn.execute(
            text("SELECT last_change_sync_at FROM sync_state WHERE entity = :e"),
            {"e": importer.CHANGES},
        ).scalar_one_or_none()
        panels: dict[str, Any] = {}
        if _may(auth, Permission.VIEW_MONEY):
            panels["today"] = _today(auth, conn)
            panels["revenue"] = _revenue(money.revenue(conn, 2))
        if _may(auth, Permission.VIEW_EXPENSES):
            panels["bills"] = _bills(money.bills_due(conn, 7), DASHBOARD_LIST)
        if _may(auth, Permission.VIEW_INVENTORY):
            low = part_search.list_parts(conn, query=None, low_stock=True, limit=DASHBOARD_LIST)
            panels["low_stock"] = [LowStockOut(**row) for row in low.rows]
        if _may(auth, Permission.VIEW_MONEY) and _may(auth, Permission.VIEW_CUSTOMERS):
            top = money.top_customers(conn, day.replace(day=1), day, DASHBOARD_LIST)
            panels["top_customers"] = [TopCustomerOut(**row) for row in top]
        if _may(auth, Permission.UPLOAD_DOCUMENTS):
            mine = None if _may(auth, Permission.VIEW_EXPENSES) else auth.session.user_id
            panels["to_review"] = conn.execute(
                text(
                    "SELECT count(*) FROM documents WHERE status = 'read' "
                    "AND (post_status IS NULL OR post_status = 'failed') "
                    "AND (CAST(:u AS uuid) IS NULL OR uploaded_by = :u)"
                ),
                {"u": mine},
            ).scalar_one()
    return DashboardOut(
        day=day,
        synced_up_to=synced,
        today=panels.get("today"),
        bills=panels.get("bills"),
        revenue=panels.get("revenue"),
        low_stock=panels.get("low_stock"),
        top_customers=panels.get("top_customers"),
        to_review=panels.get("to_review"),
    )


# ---------------------------------------------------------------------------------------------
# Company settings
# ---------------------------------------------------------------------------------------------


class CompanyOut(BaseModel):
    name: str
    slug: str
    home_currency: str
    timezone: str


class CompanyIn(BaseModel):
    timezone: str


def _company(conn: Connection) -> CompanyOut:
    row = (
        conn.execute(
            text(
                "SELECT name, slug, home_currency, timezone FROM tenants "
                "WHERE id = current_tenant_id()"
            )
        )
        .mappings()
        .one()
    )
    return CompanyOut(**{**row, "home_currency": row["home_currency"].strip()})


@router.get("/company", response_model=CompanyOut)
def get_company(auth: FullSessionDep, engine: EngineDep) -> CompanyOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        return _company(conn)


@router.patch("/company", response_model=CompanyOut)
def update_company(
    body: CompanyIn, request: Request, auth: OwnerDep, engine: EngineDep
) -> CompanyOut:
    """Owners set where the shop is, which decides when "today" starts."""
    if body.timezone not in available_timezones():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Pick a time zone from the list, like America/Toronto.",
        )
    with tenant_transaction(engine, auth.tenant.id) as conn:
        conn.execute(
            text("UPDATE tenants SET timezone = :tz WHERE id = current_tenant_id()"),
            {"tz": body.timezone},
        )
        service.audit(
            conn,
            auth.tenant.id,
            "company_updated",
            actor=auth.session.user_id,
            ip=client_ip(request),
            details={"timezone": body.timezone},
        )
        return _company(conn)
