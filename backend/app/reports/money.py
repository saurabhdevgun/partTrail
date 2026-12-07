"""Money in, money out, bills due, who owes what, and revenue.

Definitions (cash for money in/out, accrual for revenue, like QuickBooks' own reports):
- Money in: customer payments plus sales receipts (paid on the spot), by payment date.
- Money out: bill payments plus expenses paid directly (card refunds count as negative).
- Expenses: the expenses-paid-directly part of money out.
- Revenue (sales): invoices plus sales receipts, minus credit memos, before tax, by date.
- Amounts in another currency are converted with the exchange rate on the transaction.
- "Today" and "this month" are in the company's time zone.

Runs inside a tenant transaction (row-level security). Only fixed SQL; values are parameters.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

ZERO = Decimal("0.00")
HOME = "round(sum({amount} * exchange_rate), 2)"  # into the company's home currency
NET = "(total - tax_total)"


def today(conn: Connection) -> date:
    value: date = conn.execute(
        text(
            "SELECT (now() AT TIME ZONE timezone)::date FROM tenants WHERE id = current_tenant_id()"
        )
    ).scalar_one()
    return value


@dataclass(frozen=True)
class Day:
    day: date
    money_in: Decimal
    money_out: Decimal
    expenses: Decimal
    sales: Decimal


_DAILY = f"""
WITH days AS (
    SELECT d::date AS day
    FROM generate_series(CAST(:start AS date), CAST(:end AS date), interval '1 day') AS d
),
money_in AS (
    SELECT day, sum(amount) AS amount FROM (
        SELECT txn_date AS day, {HOME.format(amount="total")} AS amount FROM payments
        WHERE payment_type = 'customer_payment' AND txn_date BETWEEN :start AND :end
        GROUP BY txn_date
        UNION ALL
        SELECT txn_date, {HOME.format(amount="total")} FROM sales_documents
        WHERE doc_type = 'sales_receipt' AND txn_date BETWEEN :start AND :end
        GROUP BY txn_date
    ) x GROUP BY day
),
expenses AS (
    SELECT txn_date AS day, {HOME.format(amount="total")} AS amount FROM purchase_documents
    WHERE doc_type = 'expense' AND txn_date BETWEEN :start AND :end
    GROUP BY txn_date
),
bill_payments AS (
    SELECT txn_date AS day, {HOME.format(amount="total")} AS amount FROM payments
    WHERE payment_type = 'bill_payment' AND txn_date BETWEEN :start AND :end
    GROUP BY txn_date
),
sales AS (
    SELECT txn_date AS day,
        round(sum(CASE WHEN doc_type = 'credit_memo' THEN -1 ELSE 1 END
                  * {NET} * exchange_rate), 2) AS amount
    FROM sales_documents
    WHERE txn_date BETWEEN :start AND :end
    GROUP BY txn_date
)
SELECT days.day,
    coalesce(i.amount, 0.00) AS money_in,
    coalesce(e.amount, 0.00) + coalesce(b.amount, 0.00) AS money_out,
    coalesce(e.amount, 0.00) AS expenses,
    coalesce(s.amount, 0.00) AS sales
FROM days
LEFT JOIN money_in i ON i.day = days.day
LEFT JOIN expenses e ON e.day = days.day
LEFT JOIN bill_payments b ON b.day = days.day
LEFT JOIN sales s ON s.day = days.day
ORDER BY days.day
"""


def daily(conn: Connection, start: date, end: date) -> list[Day]:
    """One row per day from start to end, including days with nothing."""
    rows = conn.execute(text(_DAILY), {"start": start, "end": end}).all()
    return [Day(*row) for row in rows]


@dataclass(frozen=True)
class Today:
    day: date
    money_in: Decimal
    money_out: Decimal
    expenses: Decimal
    average_in: Decimal  # per day over the 30 days before today
    average_out: Decimal
    last_7_days: list[Day]


def today_summary(conn: Connection) -> Today:
    day = today(conn)
    days = daily(conn, day - timedelta(days=30), day)
    before, now = days[:-1], days[-1]
    return Today(
        day=day,
        money_in=now.money_in,
        money_out=now.money_out,
        expenses=now.expenses,
        average_in=_average([d.money_in for d in before]),
        average_out=_average([d.money_out for d in before]),
        last_7_days=days[-7:],
    )


def _average(values: list[Decimal]) -> Decimal:
    return (sum(values, ZERO) / len(values)).quantize(Decimal("0.01"))


def percent_change(now: Decimal, before: Decimal) -> Decimal | None:
    """Rounded to a whole percent; None when there is nothing to compare with."""
    if before == 0:
        return None
    return ((now - before) / abs(before) * 100).quantize(Decimal("1"))


# ---------------------------------------------------------------------------------------------
# Bills to pay
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Bills:
    day: date
    within_days: int
    bills: list[dict[str, Any]]  # overdue first, then by due date
    total: Decimal
    overdue_total: Decimal
    overdue_count: int


def bills_due(conn: Connection, within_days: int) -> Bills:
    day = today(conn)
    rows = (
        conn.execute(
            text(
                "SELECT d.id, d.doc_number, coalesce(v.display_name, d.payee_name) AS vendor, "
                "d.vendor_id, d.txn_date, d.due_date, "
                "round(d.balance * d.exchange_rate, 2) AS balance, d.currency, "
                "CAST(:day AS date) - coalesce(d.due_date, d.txn_date) AS days_overdue "
                "FROM purchase_documents d LEFT JOIN vendors v ON v.id = d.vendor_id "
                "WHERE d.doc_type = 'bill' AND d.balance > 0 "
                "AND coalesce(d.due_date, d.txn_date) <= CAST(:day AS date) + :within "
                "ORDER BY coalesce(d.due_date, d.txn_date), d.id"
            ),
            {"day": day, "within": within_days},
        )
        .mappings()
        .all()
    )
    bills = [dict(r) for r in rows]
    overdue = [b for b in bills if b["days_overdue"] > 0]
    return Bills(
        day=day,
        within_days=within_days,
        bills=bills,
        total=sum((b["balance"] for b in bills), ZERO),
        overdue_total=sum((b["balance"] for b in overdue), ZERO),
        overdue_count=len(overdue),
    )


# ---------------------------------------------------------------------------------------------
# Money owed to the company
# ---------------------------------------------------------------------------------------------

AGING_BUCKETS = ("current", "days_1_30", "days_31_60", "days_61_90", "days_over_90")


@dataclass(frozen=True)
class Receivables:
    day: date
    total: Decimal
    buckets: dict[str, Decimal]
    customers: list[dict[str, Any]]  # who owes the most first


def receivables(conn: Connection, limit: int) -> Receivables:
    day = today(conn)
    params = {"day": day, "limit": limit}
    late = "CAST(:day AS date) - coalesce(d.due_date, d.txn_date)"
    open_invoices = (
        f"SELECT d.customer_id, {late} AS late, round(d.balance * d.exchange_rate, 2) AS owed "
        "FROM sales_documents d WHERE d.doc_type = 'invoice' AND d.balance > 0"
    )
    bucket_row = (
        conn.execute(
            text(
                f"WITH o AS ({open_invoices}) SELECT "
                'coalesce(sum(owed) FILTER (WHERE late <= 0), 0.00) AS "current", '
                "coalesce(sum(owed) FILTER (WHERE late BETWEEN 1 AND 30), 0.00) AS days_1_30, "
                "coalesce(sum(owed) FILTER (WHERE late BETWEEN 31 AND 60), 0.00) AS days_31_60, "
                "coalesce(sum(owed) FILTER (WHERE late BETWEEN 61 AND 90), 0.00) AS days_61_90, "
                "coalesce(sum(owed) FILTER (WHERE late > 90), 0.00) AS days_over_90 FROM o"
            ),
            params,
        )
        .mappings()
        .one()
    )
    buckets = {name: Decimal(bucket_row[name]) for name in AGING_BUCKETS}
    rows = (
        conn.execute(
            text(
                f"WITH o AS ({open_invoices}) "
                "SELECT o.customer_id, c.display_name AS customer_name, sum(o.owed) AS owed, "
                "count(*) AS invoices, max(o.late) AS most_days_late "
                "FROM o LEFT JOIN customers c ON c.id = o.customer_id "
                "GROUP BY o.customer_id, c.display_name "
                "ORDER BY sum(o.owed) DESC, c.display_name LIMIT :limit"
            ),
            params,
        )
        .mappings()
        .all()
    )
    return Receivables(day, sum(buckets.values(), ZERO), buckets, [dict(r) for r in rows])


# ---------------------------------------------------------------------------------------------
# Revenue by month
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Revenue:
    day: date
    months: list[dict[str, Any]]  # oldest first; the last is this month so far
    this_month: Decimal
    last_month_to_date: Decimal  # last month up to the same day, for a fair comparison
    last_month: Decimal
    change_pct: Decimal | None  # this month vs last month to date


def revenue(conn: Connection, months: int) -> Revenue:
    """Revenue for each of the last `months` months (at least 2), this month so far last."""
    day = today(conn)
    first = day.replace(day=1)
    rows = (
        conn.execute(
            text(
                # Sales are added up by month in one pass, then every month is listed (with 0
                # for a month without sales). Joining month by month on a date range read
                # every sale once per month.
                "WITH m AS (SELECT generate_series(CAST(:start AS date), CAST(:first AS date), "
                "interval '1 month')::date AS month), "
                "sums AS (SELECT date_trunc('month', d.txn_date)::date AS month, round(sum("
                "CASE WHEN d.doc_type = 'credit_memo' THEN -1 ELSE 1 END "
                "* (d.total - d.tax_total) * d.exchange_rate), 2) AS revenue, "
                "count(*) FILTER (WHERE d.doc_type = 'invoice') AS invoices "
                "FROM sales_documents d WHERE d.txn_date >= :start AND d.txn_date <= :day "
                "GROUP BY 1) "
                "SELECT m.month, coalesce(s.revenue, 0.00) AS revenue, "
                "coalesce(s.invoices, 0) AS invoices "
                "FROM m LEFT JOIN sums s ON s.month = m.month ORDER BY m.month"
            ),
            {"start": _months_back(first, months - 1), "first": first, "day": day},
        )
        .mappings()
        .all()
    )
    month_rows = [dict(r) for r in rows]
    # Compare with last month up to the same day (or its last day, if shorter).
    last_month_end = first - timedelta(days=1)
    previous_first = last_month_end.replace(day=1)
    same_day = previous_first.replace(day=min(day.day, last_month_end.day))
    to_date = sum((d.sales for d in daily(conn, previous_first, same_day)), ZERO)
    this_month: Decimal = month_rows[-1]["revenue"]
    return Revenue(
        day=day,
        months=month_rows,
        this_month=this_month,
        last_month_to_date=to_date,
        last_month=month_rows[-2]["revenue"],
        change_pct=percent_change(this_month, to_date),
    )


def _months_back(first_of_month: date, count: int) -> date:
    month_index = first_of_month.year * 12 + first_of_month.month - 1 - count
    return date(month_index // 12, month_index % 12 + 1, 1)


# ---------------------------------------------------------------------------------------------
# Dashboard extras
# ---------------------------------------------------------------------------------------------


def top_customers(conn: Connection, start: date, end: date, limit: int) -> list[dict[str, Any]]:
    """Customers by sales (before tax, after credits) between two dates."""
    rows = (
        conn.execute(
            text(
                "SELECT d.customer_id, c.display_name AS customer_name, "
                "round(sum(CASE WHEN d.doc_type = 'credit_memo' THEN -1 ELSE 1 END "
                "* (d.total - d.tax_total) * d.exchange_rate), 2) AS sales "
                "FROM sales_documents d JOIN customers c ON c.id = d.customer_id "
                "WHERE d.txn_date BETWEEN :start AND :end "
                "GROUP BY d.customer_id, c.display_name "
                "HAVING sum((d.total - d.tax_total) * d.exchange_rate) <> 0 "
                "ORDER BY sales DESC, c.display_name LIMIT :limit"
            ),
            {"start": start, "end": end, "limit": limit},
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]
