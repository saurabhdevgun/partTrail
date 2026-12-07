"""The sample company the assistant is measured on: Northline Truck Parts, in Ontario.

Dates are placed relative to "today", so questions like "this month" or "overdue" always have
the same answers: this month's documents are dated today, last month's five days before the
1st, and due dates a set number of days from today. Right answers are worked out in Python from
these lists (see assistant_cases), never by running SQL, so a wrong view or query can't agree
with itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

D = Decimal


@dataclass(frozen=True)
class Customer:
    name: str
    city: str
    region: str
    active: bool = True


@dataclass(frozen=True)
class Part:
    number: str
    name: str
    price: Decimal | None
    cost: Decimal | None
    qty: Decimal | None
    reorder: Decimal | None
    type: str = "inventory"
    active: bool = True


@dataclass(frozen=True)
class Line:
    part: str | None  # part number
    qty: Decimal
    price: Decimal
    description: str = ""
    account: str | None = None  # purchases: the expense account

    @property
    def amount(self) -> Decimal:
        return (self.qty * self.price).quantize(D("0.01"))


@dataclass(frozen=True)
class Sale:
    doc_type: str  # invoice, sales_receipt, credit_memo
    number: str
    customer: str
    when: str  # "today" or "last_month"
    lines: tuple[Line, ...]
    paid: Decimal = D(0)
    due_in_days: int | None = None  # from today; negative: already overdue
    currency: str = "CAD"
    rate: Decimal = D(1)

    @property
    def total(self) -> Decimal:
        return sum((line.amount for line in self.lines), D(0))

    @property
    def balance(self) -> Decimal:
        return Decimal(0) if self.doc_type != "invoice" else self.total - self.paid


@dataclass(frozen=True)
class Purchase:
    doc_type: str  # bill, expense
    number: str
    vendor: str
    when: str
    lines: tuple[Line, ...]
    paid: Decimal = D(0)
    due_in_days: int | None = None
    payment_method: str | None = None

    @property
    def total(self) -> Decimal:
        return sum((line.amount for line in self.lines), D(0))

    @property
    def balance(self) -> Decimal:
        return Decimal(0) if self.doc_type != "bill" else self.total - self.paid


@dataclass(frozen=True)
class Payment:
    payment_type: str  # customer_payment, bill_payment
    party: str
    when: str
    total: Decimal


@dataclass
class World:
    customers: tuple[Customer, ...]
    vendors: tuple[str, ...]
    parts: tuple[Part, ...]
    sales: tuple[Sale, ...]
    purchases: tuple[Purchase, ...]
    payments: tuple[Payment, ...]
    today: date = field(default_factory=date.today)

    def day(self, when: str) -> date:
        if when == "today":
            return self.today
        if when == "last_month":
            return self.today.replace(day=1) - timedelta(days=5)
        raise ValueError(when)

    def due(self, days: int | None) -> date | None:
        return None if days is None else self.today + timedelta(days=days)

    def part(self, number: str) -> Part:
        return next(p for p in self.parts if p.number == number)

    def owed_by(self, customer: str) -> Decimal:
        """In the home currency, as customers.balance holds it."""
        return sum(
            (
                (s.balance * s.rate).quantize(D("0.01"))
                for s in self.sales
                if s.customer == customer
            ),
            D(0),
        )

    def owed_to(self, vendor: str) -> Decimal:
        return sum((p.balance for p in self.purchases if p.vendor == vendor), D(0))


def northline(today: date | None = None) -> World:
    """The company. Change it and the right answers follow; the case list says what is asked."""
    return World(
        customers=(
            Customer("Ridgeway Haulage", "Milton", "ON"),
            Customer("Maple Freight", "Mississauga", "ON"),
            Customer("O'Neil Towing", "Hamilton", "ON"),
            Customer("Côté Transport", "Montréal", "QC"),
            Customer("Prairie Line Carriers", "Regina", "SK"),
            Customer("Lakehead Logistics", "Thunder Bay", "ON"),
            Customer("Old Fleet Co", "Sudbury", "ON", active=False),
        ),
        vendors=("Fleetline Supply", "Northern Axle Co", "Petro-Canada", "Bell Canada"),
        parts=(
            Part("BC-3030", "Brake chamber 30/30", D("89.50"), D("52.00"), D(2), D(5)),
            Part("AF-11", "Air filter", D("24.00"), D("12.00"), D(40), D(10)),
            Part("SL-200", "Slack adjuster", D("145.00"), D("88.00"), D(0), D(4)),
            Part("DT-9", "Brake drum", D("310.00"), D("190.00"), D(12), D(3)),
            Part("LF-5", "Lube filter", D("18.00"), D("7.50"), D(6), D(6)),
            Part("LABOUR", "Shop labour (hour)", D("120.00"), None, None, None, type="service"),
            Part("XX-OLD", "Discontinued valve", D("40.00"), D("20.00"), D(0), D(1), active=False),
        ),
        sales=(
            Sale("invoice", "1001", "Ridgeway Haulage", "today",
                 (Line("BC-3030", D(10), D("120.00")),), due_in_days=30),
            Sale("invoice", "1002", "Maple Freight", "today",
                 (Line("AF-11", D(20), D("24.00")),), paid=D("480.00"), due_in_days=30),
            Sale("invoice", "1003", "Ridgeway Haulage", "last_month",
                 (Line("DT-9", D(10), D("290.00")),), due_in_days=-10),
            Sale("invoice", "1004", "O'Neil Towing", "last_month",
                 (Line("SL-200", D(2), D("145.00")), Line("LABOUR", D(3), D("120.00"))),
                 paid=D("350.00"), due_in_days=5),
            Sale("invoice", "1005", "Prairie Line Carriers", "last_month",
                 (Line("DT-9", D(4), D("250.00")),), due_in_days=-2, currency="USD",
                 rate=D("1.40")),
            Sale("sales_receipt", "2001", "Côté Transport", "today",
                 (Line("BC-3030", D(2), D("89.00")),)),
            Sale("credit_memo", "3001", "Maple Freight", "last_month",
                 (Line(None, D(1), D("100.00"), "Returned damaged filter box"),)),
        ),
        purchases=(
            Purchase("bill", "B-77", "Fleetline Supply", "last_month",
                     (Line("BC-3030", D(10), D("52.00")), Line("DT-9", D(5), D("190.00")),
                      Line(None, D(1), D("680.00"), "Freight", "Freight")),
                     paid=D("1000.00"), due_in_days=-3),
            Purchase("bill", "NA-5", "Northern Axle Co", "today",
                     (Line(None, D(1), D("3880.00"), "Axles", "Parts purchases"),),
                     due_in_days=20),
            Purchase("expense", "48213", "Petro-Canada", "today",
                     (Line(None, D(1), D("269.62"), "Diesel", "Fuel"),), payment_method="card"),
            Purchase("expense", "47110", "Petro-Canada", "last_month",
                     (Line(None, D(1), D("310.00"), "Diesel", "Fuel"),), payment_method="card"),
            Purchase("expense", "BELL-12", "Bell Canada", "today",
                     (Line(None, D(1), D("95.00"), "Phone", "Phone"),), payment_method="card"),
        ),
        payments=(
            Payment("customer_payment", "Maple Freight", "today", D("480.00")),
            Payment("customer_payment", "O'Neil Towing", "last_month", D("350.00")),
            Payment("bill_payment", "Fleetline Supply", "last_month", D("1000.00")),
        ),
        today=today or date.today(),
    )  # fmt: skip


def seed(conn: Connection, tenant_id: UUID, world: World) -> None:
    """Put the world into a company's database (the connection is that company's, tenant set)."""

    def insert(sql: str, **params: Any) -> Any:
        return conn.execute(text(sql), {"t": tenant_id, **params}).scalar_one()

    customers = {
        c.name: insert(
            "INSERT INTO customers (tenant_id, display_name, billing_city, billing_region, "
            "balance, active) VALUES (:t, :n, :c, :r, :b, :a) RETURNING id",
            n=c.name,
            c=c.city,
            r=c.region,
            b=world.owed_by(c.name),
            a=c.active,
        )
        for c in world.customers
    }
    vendors = {
        v: insert(
            "INSERT INTO vendors (tenant_id, display_name, balance) VALUES (:t, :n, :b) "
            "RETURNING id",
            n=v,
            b=world.owed_to(v),
        )
        for v in world.vendors
    }
    items = {
        p.number: insert(
            "INSERT INTO items (tenant_id, name, sku, type, unit_price, purchase_cost, "
            "qty_on_hand, reorder_point, active) VALUES (:t, :n, :s, CAST(:k AS item_type), "
            ":p, :c, :q, :r, :a) RETURNING id",
            n=p.name,
            s=p.number,
            k=p.type,
            p=p.price,
            c=p.cost,
            q=p.qty,
            r=p.reorder,
            a=p.active,
        )
        for p in world.parts
    }
    for s in world.sales:
        doc = insert(
            "INSERT INTO sales_documents (tenant_id, doc_type, doc_number, customer_id, txn_date, "
            "due_date, total, balance, currency, exchange_rate) VALUES (:t, "
            "CAST(:k AS sales_doc_type), :n, :c, :d, :due, :tot, :bal, :cur, :rate) RETURNING id",
            k=s.doc_type,
            n=s.number,
            c=customers[s.customer],
            d=world.day(s.when),
            due=world.due(s.due_in_days),
            tot=s.total,
            bal=s.balance,
            cur=s.currency,
            rate=s.rate,
        )
        for n, line in enumerate(s.lines, start=1):
            conn.execute(
                text(
                    "INSERT INTO sales_lines (tenant_id, document_id, line_num, item_id, "
                    "description, qty, unit_price, amount) VALUES (:t, :d, :n, :i, :desc, :q, "
                    ":p, :a)"
                ),
                {
                    "t": tenant_id,
                    "d": doc,
                    "n": n,
                    "i": items[line.part] if line.part else None,
                    "desc": line.description or (world.part(line.part).name if line.part else ""),
                    "q": line.qty,
                    "p": line.price,
                    "a": line.amount,
                },
            )
    for p in world.purchases:
        doc = insert(
            "INSERT INTO purchase_documents (tenant_id, doc_type, doc_number, vendor_id, "
            "payee_name, payment_method, txn_date, due_date, total, balance) VALUES (:t, "
            "CAST(:k AS purchase_doc_type), :n, :v, :payee, :m, :d, :due, :tot, :bal) "
            "RETURNING id",
            k=p.doc_type,
            n=p.number,
            v=vendors[p.vendor],
            payee=p.vendor,
            m=p.payment_method,
            d=world.day(p.when),
            due=world.due(p.due_in_days),
            tot=p.total,
            bal=p.balance,
        )
        for n, line in enumerate(p.lines, start=1):
            conn.execute(
                text(
                    "INSERT INTO purchase_lines (tenant_id, document_id, line_num, item_id, "
                    "account_name, description, qty, unit_cost, amount) VALUES (:t, :d, :n, :i, "
                    ":acc, :desc, :q, :c, :a)"
                ),
                {
                    "t": tenant_id,
                    "d": doc,
                    "n": n,
                    "i": items[line.part] if line.part else None,
                    "acc": line.account or ("Inventory" if line.part else None),
                    "desc": line.description or (world.part(line.part).name if line.part else ""),
                    "q": line.qty,
                    "c": line.price,
                    "a": line.amount,
                },
            )
    for pay in world.payments:
        customer = pay.payment_type == "customer_payment"
        conn.execute(
            text(
                "INSERT INTO payments (tenant_id, payment_type, customer_id, vendor_id, txn_date, "
                "total) VALUES (:t, CAST(:k AS payment_type), :c, :v, :d, :tot)"
            ),
            {
                "t": tenant_id,
                "k": pay.payment_type,
                "c": customers[pay.party] if customer else None,
                "v": None if customer else vendors[pay.party],
                "d": world.day(pay.when),
                "tot": pay.total,
            },
        )
