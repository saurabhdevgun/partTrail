"""Customers: the searchable list, one customer's numbers, and their invoices by part.

Every query runs inside a tenant transaction, so row-level security limits it to one company.
Pieces of SQL are only ever chosen from the fixed strings below; what people type is always a
bound parameter.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Connection, text

from app.search import text as t

Filter = Literal["all", "owes", "special_prices", "quiet"]
Sort = Literal["relevance", "name", "owes", "last_purchase"]
Status = Literal["all", "unpaid", "paid"]

QUIET_DAYS = 90
SALES_TYPES = "('invoice', 'sales_receipt')"


# Per-customer numbers, computed once per query.
def _stats(only: str) -> str:
    """The per-customer figures; `only` limits them to the customers a search matched."""
    return f"""
stats AS (
    SELECT customer_id,
        max(txn_date) FILTER (WHERE doc_type IN {SALES_TYPES}) AS last_purchase,
        coalesce(sum(total) FILTER (
            WHERE doc_type IN {SALES_TYPES} AND txn_date >= date_trunc('year', current_date)
        ), 0) - coalesce(sum(total) FILTER (
            WHERE doc_type = 'credit_memo' AND txn_date >= date_trunc('year', current_date)
        ), 0) AS sales_this_year,
        count(*) FILTER (
            WHERE doc_type IN {SALES_TYPES} AND txn_date >= date_trunc('year', current_date)
        ) AS invoices_this_year,
        coalesce(sum(balance) FILTER (
            WHERE doc_type = 'invoice' AND due_date < current_date - 30
        ), 0) AS overdue_30
    FROM sales_documents
    WHERE customer_id IS NOT NULL {only.format(col="customer_id")}
    GROUP BY customer_id
),
specials AS (
    -- The last price each customer paid for each part (as v_last_customer_price), lean: only
    -- the columns needed are sorted, and list prices are looked up for the final pairs only.
    SELECT lp.customer_id, count(*) AS special_prices,
        avg(round((lp.unit_price - i.unit_price) / nullif(i.unit_price, 0) * 100, 2))
            AS avg_discount_pct
    FROM (
        SELECT DISTINCT ON (d.customer_id, l.item_id) d.customer_id, l.item_id, l.unit_price
        FROM sales_lines l JOIN sales_documents d ON d.id = l.document_id
        WHERE d.customer_id IS NOT NULL AND l.item_id IS NOT NULL
            AND d.doc_type IN {SALES_TYPES} {only.format(col="d.customer_id")}
        ORDER BY d.customer_id, l.item_id, d.txn_date DESC, d.id DESC
    ) lp
    JOIN items i ON i.id = lp.item_id
    WHERE lp.unit_price < i.unit_price
    GROUP BY lp.customer_id
)"""


_COLUMNS = """
    c.id, c.display_name, c.company_name, c.email, c.phone, c.billing_city, c.billing_region,
    c.balance, c.active, s.last_purchase,
    coalesce(s.sales_this_year, 0) AS sales_this_year,
    coalesce(s.invoices_this_year, 0) AS invoices_this_year,
    coalesce(s.overdue_30, 0) AS overdue_30,
    coalesce(sp.special_prices, 0) AS special_prices,
    sp.avg_discount_pct"""

# The tabs whose counts the list shows, beside "all".
COUNTED: tuple[Filter, ...] = ("owes", "special_prices", "quiet")

_QUIET = f"(last_purchase IS NULL OR last_purchase < current_date - {QUIET_DAYS})"
_FILTERS: dict[Filter, str] = {
    "all": "true",
    "owes": "balance > 0",
    "special_prices": "special_prices > 0",
    "quiet": _QUIET,
}
_SORTS: dict[Sort, str] = {
    "relevance": "rank, lower(display_name), id",
    "name": "lower(display_name), id",
    "owes": "balance DESC, lower(display_name), id",
    "last_purchase": "last_purchase DESC NULLS LAST, lower(display_name), id",
}


def _match(query: str | None) -> tuple[str, str, dict[str, Any]]:
    """WHERE condition and rank expression for a typed search, with their parameters."""
    if query is None:
        return "true", "0", {}
    params: dict[str, Any] = {"q": query, "pre": t.prefix(query), "has": t.contains(query)}
    other = [
        "c.email ILIKE :has ESCAPE '\\'",
        "c.billing_city ILIKE :has ESCAPE '\\'",
    ]
    digits = t.phone_digits(query)
    if digits:
        params["digits"] = f"%{digits}%"
        other.append("regexp_replace(coalesce(c.phone, ''), '\\D', '', 'g') LIKE :digits")
    others = " OR ".join(other)
    names = "c.display_name ILIKE :has ESCAPE '\\' OR c.company_name ILIKE :has ESCAPE '\\'"
    # `%` is similarity >= 0.3 (pg_trgm's default threshold), and unlike calling similarity()
    # it can use the trigram index on names.
    fuzzy = "c.display_name % :q"
    condition = f"({names} OR {others} OR {fuzzy})"
    rank = (
        "CASE WHEN c.display_name ILIKE :pre ESCAPE '\\' THEN 0 "
        f"WHEN {names} THEN 1 WHEN {others} THEN 2 ELSE 3 END"
    )
    return condition, rank, params


def _base(query: str | None, include_inactive: bool) -> tuple[str, dict[str, Any]]:
    condition, rank, params = _match(query)
    active = "true" if include_inactive else "c.active"
    # A search works out the figures only for the customers it found, not for everyone.
    matched, only, where = "", "", f"{condition} AND {active}"
    if query is not None:  # the match is worked out once, and reused
        matched = f"matched AS MATERIALIZED (SELECT c.id FROM customers c WHERE {where}), "
        only = "AND {col} IN (SELECT id FROM matched)"
        where = "c.id IN (SELECT id FROM matched)"
    sql = (
        f"WITH {matched}{_stats(only)}, base AS (SELECT {_COLUMNS}, {rank} AS rank "
        "FROM customers c LEFT JOIN stats s ON s.customer_id = c.id "
        "LEFT JOIN specials sp ON sp.customer_id = c.id "
        f"WHERE {where})"
    )
    return sql, params


@dataclass(frozen=True)
class CustomerPage:
    rows: list[dict[str, Any]]
    total: int
    counts: dict[Filter, int]


def list_customers(
    conn: Connection,
    *,
    query: str | None,
    filter_: Filter = "all",
    sort: Sort = "relevance",
    limit: int = 50,
    offset: int = 0,
    include_inactive: bool = False,
    counts: bool = True,
) -> CustomerPage:
    base, params = _base(t.clean(query), include_inactive)
    params = {**params, "limit": limit, "offset": offset}
    order = f"WHERE {_FILTERS[filter_]} ORDER BY {_SORTS[sort]} LIMIT :limit OFFSET :offset"
    if not counts:
        rows = conn.execute(
            text(f"{base} SELECT *, count(*) OVER () AS total FROM base {order}"), params
        ).mappings()
        page = [dict(r) for r in rows]
        total = int(page[0]["total"]) if page else 0
        for row in page:
            row.pop("total")
        return CustomerPage(page, total, {})
    # One pass: the tab counts are window totals over every match, taken before the chosen
    # tab's filter and the page limit apply (the per-customer figures are costly to work out).
    windowed = (
        f"{base}, counted AS (SELECT *, count(*) OVER () AS n_all, "
        + ", ".join(
            f"count(*) FILTER (WHERE {_FILTERS[name]}) OVER () AS n_{name}" for name in COUNTED
        )
        + f" FROM base) SELECT *, count(*) OVER () AS total FROM counted {order}"
    )
    page = [dict(r) for r in conn.execute(text(windowed), params).mappings()]
    chips: dict[Filter, int]
    if page:
        first = page[0]
        chips = {"all": int(first["n_all"])}
        chips.update({name: int(first[f"n_{name}"]) for name in COUNTED})
        total = int(first["total"])
    else:  # past the end, or nothing matches: the counts still say how many there are
        found = (
            conn.execute(
                text(
                    f"{base} SELECT count(*) AS n_all, "
                    + ", ".join(
                        f"count(*) FILTER (WHERE {_FILTERS[name]}) AS n_{name}" for name in COUNTED
                    )
                    + " FROM base"
                ),
                params,
            )
            .mappings()
            .one()
        )
        chips = {"all": int(found["n_all"])}
        chips.update({name: int(found[f"n_{name}"]) for name in COUNTED})
        total = chips[filter_]
    for row in page:
        for key in ("total", "n_all", *(f"n_{name}" for name in COUNTED)):
            row.pop(key)
    return CustomerPage(page, total, chips)


def get_customer(conn: Connection, customer_id: UUID) -> dict[str, Any] | None:
    base, params = _base(None, include_inactive=True)
    row = (
        conn.execute(
            text(f"{base} SELECT * FROM base WHERE id = :id"),
            {**params, "id": customer_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    parts = conn.execute(
        text(
            "SELECT count(DISTINCT l.item_id) FROM sales_lines l "
            "JOIN sales_documents d ON d.id = l.document_id "
            f"WHERE d.customer_id = :id AND d.doc_type IN {SALES_TYPES}"
        ),
        {"id": customer_id},
    ).scalar_one()
    return {**row, "parts_bought": int(parts)}


# ---------------------------------------------------------------------------------------------
# A customer's invoices, optionally only those with a given part
# ---------------------------------------------------------------------------------------------


def parts_matching(conn: Connection, part: str) -> list[dict[str, Any]]:
    """Items whose part number equals what was typed, ignoring case, spaces and dashes."""
    key = t.part_key(part)
    if not key:
        return []
    rows = (
        conn.execute(
            text(
                "SELECT id, part_number, name, unit_price AS list_price FROM items "
                "WHERE part_number_norm = :key ORDER BY active DESC, part_number, id"
            ),
            {"key": key},
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


_STATUS: dict[Status, str] = {
    "all": "true",
    "unpaid": "d.balance > 0",
    "paid": "d.balance = 0",
}


@dataclass(frozen=True)
class InvoicePage:
    rows: list[dict[str, Any]]
    total: int  # matching every filter
    all_total: int  # this customer's invoices and receipts, before filters


def customer_invoices(
    conn: Connection,
    customer_id: UUID,
    *,
    item_ids: list[UUID] | None,
    status: Status = "all",
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 50,
    offset: int = 0,
) -> InvoicePage:
    """Invoices and sales receipts, newest first. With item_ids, only those that include one
    of those parts, each with its matching lines."""
    conditions = [
        "d.customer_id = :customer",
        f"d.doc_type IN {SALES_TYPES}",
        _STATUS[status],
    ]
    params: dict[str, Any] = {"customer": customer_id, "limit": limit, "offset": offset}
    if date_from:
        conditions.append("d.txn_date >= :date_from")
        params["date_from"] = date_from
    if date_to:
        conditions.append("d.txn_date <= :date_to")
        params["date_to"] = date_to
    if item_ids is not None:
        conditions.append(
            "EXISTS (SELECT 1 FROM sales_lines l WHERE l.document_id = d.id "
            "AND l.item_id = ANY(:items))"
        )
        params["items"] = item_ids
    where = " AND ".join(conditions)
    rows = (
        conn.execute(
            text(
                "SELECT d.id, d.doc_type::text AS doc_type, d.doc_number, d.txn_date, d.due_date, "
                "d.total, d.balance, d.currency, count(*) OVER () AS total_count "
                f"FROM sales_documents d WHERE {where} "
                "ORDER BY d.txn_date DESC, d.doc_number DESC NULLS LAST, d.id "
                "LIMIT :limit OFFSET :offset"
            ),
            params,
        )
        .mappings()
        .all()
    )
    invoices = [dict(r) for r in rows]
    if item_ids is not None and invoices:
        lines = (
            conn.execute(
                text(
                    "SELECT l.document_id, l.line_num, i.part_number, l.qty, l.unit_price, "
                    "l.amount "
                    "FROM sales_lines l JOIN items i ON i.id = l.item_id "
                    "WHERE l.document_id = ANY(:docs) AND l.item_id = ANY(:items) "
                    "ORDER BY l.line_num"
                ),
                {"docs": [r["id"] for r in invoices], "items": item_ids},
            )
            .mappings()
            .all()
        )
        by_doc: dict[UUID, list[dict[str, Any]]] = {}
        for line in lines:
            by_doc.setdefault(line["document_id"], []).append(dict(line))
        for invoice in invoices:
            invoice["matching_lines"] = by_doc.get(invoice["id"], [])
    all_total = conn.execute(
        text(
            "SELECT count(*) FROM sales_documents d "
            f"WHERE d.customer_id = :customer AND d.doc_type IN {SALES_TYPES}"
        ),
        {"customer": customer_id},
    ).scalar_one()
    total = int(invoices[0]["total_count"]) if invoices else 0
    if not invoices and offset:
        total = int(
            conn.execute(
                text(f"SELECT count(*) FROM sales_documents d WHERE {where}"),
                params,
            ).scalar_one()
        )
    return InvoicePage(invoices, total, int(all_total))


def part_summary(conn: Connection, customer_id: UUID, item_ids: list[UUID]) -> dict[str, Any]:
    """What this customer paid for these parts: last price, how often, on average."""
    row = (
        conn.execute(
            text(
                "SELECT count(DISTINCT document_id) AS invoices, coalesce(sum(qty), 0) AS qty, "
                "CASE WHEN sum(qty) > 0 THEN round(sum(qty * unit_price) / sum(qty), 4) END "
                "AS average_price FROM v_price_history "
                "WHERE customer_id = :customer AND item_id = ANY(:items)"
            ),
            {"customer": customer_id, "items": item_ids},
        )
        .mappings()
        .one()
    )
    last = (
        conn.execute(
            text(
                "SELECT unit_price AS last_price, list_price, diff_from_list_pct, txn_date, "
                "doc_number, document_id FROM v_price_history "
                "WHERE customer_id = :customer AND item_id = ANY(:items) "
                "ORDER BY txn_date DESC, document_id DESC LIMIT 1"
            ),
            {"customer": customer_id, "items": item_ids},
        )
        .mappings()
        .one_or_none()
    )
    return {
        "invoices": int(row["invoices"]),
        "qty": Decimal(row["qty"]),
        "average_price": row["average_price"],
        **(dict(last) if last else {}),
    }


@dataclass(frozen=True)
class Page:
    rows: list[dict[str, Any]]
    total: int


def customer_parts(
    conn: Connection,
    customer_id: UUID,
    *,
    special_only: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> Page:
    """Each part this customer has bought: how often, how many, and the last price paid
    against the list price. special_only: just the parts last sold below list (the customer's
    special prices), biggest discount first; otherwise most recently bought first."""
    order = "diff_pct, part_number" if special_only else "last_sold_on DESC, part_number"
    rows = (
        conn.execute(
            text(
                f"""
WITH lines AS (
    SELECT l.item_id, d.id AS doc_id, d.doc_number, d.txn_date, l.qty, l.unit_price
    FROM sales_lines l JOIN sales_documents d ON d.id = l.document_id
    WHERE d.customer_id = :customer AND l.item_id IS NOT NULL AND d.doc_type IN {SALES_TYPES}
),
last AS (
    SELECT DISTINCT ON (item_id) item_id, unit_price AS last_price, txn_date AS last_sold_on,
        doc_number AS last_doc_number, doc_id AS last_document_id
    FROM lines ORDER BY item_id, txn_date DESC, doc_id DESC
),
totals AS (
    SELECT item_id, count(DISTINCT doc_id) AS invoices, coalesce(sum(qty), 0) AS qty
    FROM lines GROUP BY item_id
),
found AS (
    SELECT i.id, i.part_number, i.name, i.unit_price AS list_price, t.invoices, t.qty,
        last.last_price, last.last_sold_on, last.last_doc_number, last.last_document_id,
        round((last.last_price - i.unit_price) / nullif(i.unit_price, 0) * 100, 2) AS diff_pct
    FROM totals t JOIN last USING (item_id) JOIN items i ON i.id = t.item_id
)
SELECT *, count(*) OVER () AS total_rows FROM found
WHERE NOT CAST(:special AS boolean) OR last_price < list_price
ORDER BY {order} LIMIT :limit OFFSET :offset
"""  # noqa: S608 - fixed SQL; the order is one of two constants above
            ),
            {"customer": customer_id, "special": special_only, "limit": limit, "offset": offset},
        )
        .mappings()
        .all()
    )
    total = int(rows[0]["total_rows"]) if rows else 0
    return Page([dict(r) for r in rows], total)


def customer_payments(
    conn: Connection, customer_id: UUID, *, limit: int = 50, offset: int = 0
) -> Page:
    """Payments received from this customer, newest first."""
    rows = (
        conn.execute(
            text(
                "SELECT id, txn_date, total, currency, payment_method, "
                "count(*) OVER () AS total_rows FROM payments "
                "WHERE customer_id = :customer AND payment_type = 'customer_payment' "
                "ORDER BY txn_date DESC, id LIMIT :limit OFFSET :offset"
            ),
            {"customer": customer_id, "limit": limit, "offset": offset},
        )
        .mappings()
        .all()
    )
    return Page([dict(r) for r in rows], int(rows[0]["total_rows"]) if rows else 0)
