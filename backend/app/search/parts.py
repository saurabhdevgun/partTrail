"""Parts: search by part number or name, one part's details, and what each customer paid.

Runs inside a tenant transaction (row-level security). SQL fragments are fixed strings; what
people type is always a bound parameter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from app.search import text as t

_LOW_STOCK = (
    "(i.type = 'inventory' AND i.reorder_point IS NOT NULL "
    "AND coalesce(i.qty_on_hand, 0) <= i.reorder_point)"
)
_COLUMNS = f"""
    i.id, i.part_number, i.name, i.description, i.type::text AS type, i.unit_price AS list_price,
    i.purchase_cost, i.qty_on_hand, i.reorder_point, i.active, {_LOW_STOCK} AS low_stock"""


def _match(query: str | None) -> tuple[str, str, str, dict[str, Any]]:
    """WHERE condition, rank, and closeness for a typed search, with their parameters.

    Best first: the exact part number, then part numbers starting with it, containing it,
    then names and descriptions, then near misses (typos) on either.
    """
    if query is None:
        return "true", "0::int", "0::real", {}  # constants, not column positions
    key = t.part_key(query)
    params: dict[str, Any] = {"q": query, "has": t.contains(query)}
    words = "(i.name ILIKE :has ESCAPE '\\' OR i.description ILIKE :has ESCAPE '\\')"
    near_name = "similarity(i.name, :q) >= 0.3"
    if not key:  # only punctuation typed: search names alone
        return (
            f"({words} OR {near_name})",
            f"CASE WHEN {words} THEN 3 ELSE 4 END",
            ("similarity(i.name, :q)"),
            params,
        )
    params.update(key=key, key_pre=t.prefix(key), key_has=t.contains(key))
    near_part = "similarity(i.part_number_norm, :key) >= 0.4"
    condition = f"(i.part_number_norm LIKE :key_has OR {words} OR {near_part} OR {near_name})"
    rank = (
        "CASE WHEN i.part_number_norm = :key THEN 0 "
        "WHEN i.part_number_norm LIKE :key_pre THEN 1 "
        "WHEN i.part_number_norm LIKE :key_has THEN 2 "
        f"WHEN {words} THEN 3 ELSE 4 END"
    )
    closeness = "greatest(similarity(i.part_number_norm, :key), similarity(i.name, :q))"
    return condition, rank, closeness, params


@dataclass(frozen=True)
class PartPage:
    rows: list[dict[str, Any]]
    total: int


def list_parts(
    conn: Connection,
    *,
    query: str | None,
    low_stock: bool = False,
    include_inactive: bool = False,
    include_services: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> PartPage:
    condition, rank, closeness, params = _match(t.clean(query))
    filters = [condition]
    if not include_inactive:
        filters.append("i.active")
    if not include_services:
        # QuickBooks services (labour, catering, rentals) are things sold or bought, not parts.
        filters.append("i.type <> 'service'")
    if low_stock:
        filters.append(_LOW_STOCK)
    rows = (
        conn.execute(
            text(
                f"SELECT {_COLUMNS}, count(*) OVER () AS total FROM items i "
                f"WHERE {' AND '.join(filters)} "
                f"ORDER BY {rank}, {closeness} DESC, i.part_number_norm, i.id "
                "LIMIT :limit OFFSET :offset"
            ),
            {**params, "limit": limit, "offset": offset},
        )
        .mappings()
        .all()
    )
    total = int(rows[0]["total"]) if rows else 0
    return PartPage([dict(r) for r in rows], total)


def get_part(conn: Connection, item_id: UUID) -> dict[str, Any] | None:
    row = (
        conn.execute(text(f"SELECT {_COLUMNS} FROM items i WHERE i.id = :id"), {"id": item_id})
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    last_bought = (
        conn.execute(
            text(
                "SELECT d.txn_date, coalesce(v.display_name, d.payee_name) AS vendor, l.qty, "
                "l.unit_cost FROM purchase_lines l "
                "JOIN purchase_documents d ON d.id = l.document_id "
                "LEFT JOIN vendors v ON v.id = d.vendor_id "
                "WHERE l.item_id = :id AND d.doc_type IN ('bill', 'expense') "
                "ORDER BY d.txn_date DESC, d.id DESC LIMIT 1"
            ),
            {"id": item_id},
        )
        .mappings()
        .one_or_none()
    )
    # What each one cost on average: purchases weighted by quantity, over the last 12 months
    # (older costs say little about what the next one will cost).
    average = (
        conn.execute(
            text(
                "SELECT round(sum(l.qty * l.unit_cost) / nullif(sum(l.qty), 0), 4) AS cost, "
                "count(DISTINCT d.id) AS purchases FROM purchase_lines l "
                "JOIN purchase_documents d ON d.id = l.document_id "
                "WHERE l.item_id = :id AND d.doc_type IN ('bill', 'expense') "
                "AND l.qty > 0 AND l.unit_cost IS NOT NULL "
                "AND d.txn_date >= current_date - interval '12 months'"
            ),
            {"id": item_id},
        )
        .mappings()
        .one()
    )
    prices = (
        conn.execute(
            text(
                "SELECT count(*) AS customers, min(last_price) AS lowest, "
                "max(last_price) AS highest FROM v_last_customer_price WHERE item_id = :id"
            ),
            {"id": item_id},
        )
        .mappings()
        .one()
    )
    return {
        **row,
        "last_bought": dict(last_bought) if last_bought else None,
        "average_cost": average["cost"],
        "average_cost_purchases": int(average["purchases"]),
        "customer_prices": dict(prices),
    }


def customer_prices(
    conn: Connection,
    item_id: UUID,
    *,
    customer: str | None = None,
    customer_id: UUID | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """The last price each customer paid for this part, cheapest deals first, with how many
    times they bought it. Narrow to one customer by id, or by name as typed."""
    conditions = ["p.item_id = :item"]
    params: dict[str, Any] = {"item": item_id, "limit": limit}
    query = t.clean(customer)
    if query:
        conditions.append(
            "(p.customer_name ILIKE :has ESCAPE '\\' OR similarity(p.customer_name, :q) >= 0.3)"
        )
        params.update(q=query, has=t.contains(query))
    if customer_id:
        conditions.append("p.customer_id = :customer_id")
        params["customer_id"] = customer_id
    rows = (
        conn.execute(
            text(
                "SELECT p.customer_id, p.customer_name, p.last_price, p.list_price, "
                "p.diff_from_list_pct, p.last_sold_on, p.doc_number, p.document_id, "
                "(SELECT count(*) FROM v_price_history h WHERE h.item_id = p.item_id "
                "AND h.customer_id = p.customer_id) AS times_bought "
                f"FROM v_last_customer_price p WHERE {' AND '.join(conditions)} "
                "ORDER BY p.diff_from_list_pct NULLS LAST, lower(p.customer_name), p.customer_id "
                "LIMIT :limit"
            ),
            params,
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def invoices_by_number(conn: Connection, query: str, limit: int) -> list[dict[str, Any]]:
    """Invoices and receipts whose number starts with what was typed (for the search bar)."""
    rows = (
        conn.execute(
            text(
                "SELECT d.id, d.doc_type::text AS doc_type, d.doc_number, d.txn_date, d.total, "
                "d.balance, d.customer_id, c.display_name AS customer_name "
                "FROM sales_documents d LEFT JOIN customers c ON c.id = d.customer_id "
                "WHERE d.doc_number ILIKE :pre ESCAPE '\\' "
                "AND d.doc_type IN ('invoice', 'sales_receipt', 'credit_memo') "
                "ORDER BY d.txn_date DESC, d.id LIMIT :limit"
            ),
            {"pre": t.prefix(query), "limit": limit},
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]
