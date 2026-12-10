"""The views the assistant may query (schema `ai`, migration 0010) and who may see each.

The assistant only ever sees the views the person's role allows: a sales user asking about
expenses gets told it's not something they can see, not a query that reads them anyway.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.auth.permissions import Permission, Role, can


@dataclass(frozen=True)
class View:
    name: str
    needs: frozenset[Permission]
    about: str
    columns: tuple[tuple[str, str], ...]


def _view(name: str, needs: set[Permission], about: str, *columns: tuple[str, str]) -> View:
    return View(name, frozenset(needs), about, columns)


P = Permission
VIEWS: tuple[View, ...] = (
    _view(
        "parts",
        {P.VIEW_INVENTORY},
        "Parts and other items sold.",
        ("id", "uuid"),
        ("part_number", "text: the SKU, or the name when there is no SKU"),
        ("name", "text"),
        ("description", "text"),
        ("type", "text: inventory, non_inventory, service or other"),
        ("list_price", "numeric: normal selling price"),
        ("qty_on_hand", "numeric: stock on hand, inventory parts only"),
        ("reorder_point", "numeric"),
        ("active", "boolean"),
    ),
    _view(
        "part_costs",
        {P.VIEW_COSTS},
        "What each part costs to buy.",
        ("part_id", "uuid: parts.id"),
        ("cost", "numeric: purchase cost per unit"),
    ),
    _view(
        "customers",
        {P.VIEW_CUSTOMERS},
        "Customers.",
        ("id", "uuid"),
        ("name", "text"),
        ("company", "text"),
        ("city", "text"),
        ("region", "text: province or state"),
        ("active", "boolean"),
    ),
    _view(
        "customer_balances",
        {P.VIEW_MONEY},
        "What each customer owes now, in the home currency.",
        ("customer_id", "uuid: customers.id"),
        ("balance", "numeric"),
    ),
    _view(
        "sales_docs",
        {P.VIEW_CUSTOMERS, P.VIEW_PRICES},
        "Invoices, sales receipts (counter sales, paid on the spot) and credit memos.",
        ("id", "uuid"),
        ("doc_type", "text: invoice, sales_receipt or credit_memo"),
        ("doc_number", "text"),
        ("customer_id", "uuid: customers.id"),
        ("txn_date", "date"),
        ("due_date", "date"),
        ("total", "numeric: in the document currency, tax included"),
        ("tax_total", "numeric"),
        ("balance", "numeric: still unpaid, document currency"),
        ("currency", "text: CAD or USD"),
        ("exchange_rate", "numeric: multiply to get the home currency"),
        ("total_home", "numeric: total in the home currency"),
        ("balance_home", "numeric: unpaid amount in the home currency"),
    ),
    _view(
        "sales_lines",
        {P.VIEW_CUSTOMERS, P.VIEW_PRICES},
        "Lines of sales documents: which part, how many, at what price.",
        ("document_id", "uuid: sales_docs.id"),
        ("doc_type", "text"),
        ("doc_number", "text"),
        ("txn_date", "date"),
        ("customer_id", "uuid: customers.id"),
        ("part_id", "uuid: parts.id, null for lines that aren't a part"),
        ("description", "text"),
        ("qty", "numeric"),
        ("unit_price", "numeric: price charged per unit, document currency"),
        ("amount", "numeric: line total before tax, document currency"),
        ("currency", "text"),
        ("amount_home", "numeric: line total in the home currency"),
    ),
    _view(
        "vendors",
        {P.VIEW_EXPENSES},
        "Suppliers and other vendors.",
        ("id", "uuid"),
        ("name", "text"),
        ("company", "text"),
        ("balance", "numeric: what the company owes them now"),
        ("active", "boolean"),
    ),
    _view(
        "purchase_docs",
        {P.VIEW_EXPENSES},
        "Bills (to pay later), expenses (paid by cheque, card or cash) and vendor credits.",
        ("id", "uuid"),
        ("doc_type", "text: bill, expense or vendor_credit"),
        ("doc_number", "text"),
        ("vendor_id", "uuid: vendors.id, may be null for expenses"),
        ("payee_name", "text: who was paid when there is no vendor"),
        ("payment_method", "text"),
        ("txn_date", "date"),
        ("due_date", "date: bills only"),
        ("total", "numeric: document currency"),
        ("tax_total", "numeric"),
        ("balance", "numeric: unpaid, bills only"),
        ("currency", "text"),
        ("exchange_rate", "numeric"),
        ("total_home", "numeric"),
        ("balance_home", "numeric"),
    ),
    _view(
        "purchase_lines",
        {P.VIEW_EXPENSES},
        "Lines of bills and expenses: the expense account or part bought.",
        ("document_id", "uuid: purchase_docs.id"),
        ("doc_type", "text"),
        ("txn_date", "date"),
        ("vendor_id", "uuid"),
        ("part_id", "uuid: parts.id when a part was bought"),
        ("account", "text: expense account, such as Fuel or Rent"),
        ("description", "text"),
        ("qty", "numeric"),
        ("unit_cost", "numeric"),
        ("amount", "numeric: document currency"),
        ("currency", "text"),
        ("amount_home", "numeric"),
    ),
    _view(
        "payments",
        {P.VIEW_MONEY},
        "Money received from customers (customer_payment) and paid to vendors (bill_payment). "
        "Sales receipts and expenses are paid on the spot and are not repeated here.",
        ("id", "uuid"),
        ("payment_type", "text: customer_payment or bill_payment"),
        ("customer_id", "uuid"),
        ("vendor_id", "uuid"),
        ("txn_date", "date"),
        ("total", "numeric: document currency"),
        ("currency", "text"),
        ("total_home", "numeric"),
        ("payment_method", "text"),
    ),
)

ALL_VIEWS = frozenset(v.name for v in VIEWS)

# How each view is named under an answer ("From your data: invoices, parts").
TITLES: dict[str, str] = {
    "parts": "parts",
    "part_costs": "part costs",
    "customers": "customers",
    "customer_balances": "what customers owe",
    "sales_docs": "invoices and sales receipts",
    "sales_lines": "invoice lines",
    "vendors": "suppliers",
    "purchase_docs": "bills and expenses",
    "purchase_lines": "bill and expense lines",
    "payments": "payments",
}


def allowed(role: Role) -> tuple[View, ...]:
    return tuple(v for v in VIEWS if all(can(role, p) for p in v.needs))


def describe(views: tuple[View, ...]) -> str:
    """The schema as the model sees it."""
    parts = []
    for v in views:
        cols = "\n".join(f"  {name}: {kind}" for name, kind in v.columns)
        parts.append(f"{v.name}: {v.about}\n{cols}")
    return "\n\n".join(parts)
