"""Speed with a busy company's worth of data.

A company several years into PartTrail: 10,000 customers, 20,000 parts, 40,000 invoices and
sales receipts with 120,000 lines, 12,000 bills and expenses, 12,000 payments. Every screen's
API calls are timed (the middle of five tries, after one to warm up) and must answer within the
budget, measured on GitHub's small CI machines; production is faster.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable

import pytest
from sqlalchemy import text

from app.db.session import tenant_transaction

from .helpers import Company, SignedIn, owner_with_2fa

pytestmark = pytest.mark.db

BUDGET_MS = 400  # per call; most take a fraction of this
# The whole customer list works out every customer's figures (last purchase, sales this year,
# special prices) live from all their invoices: about 350 ms at this size on CI machines. If a
# company grows well past it, the next step is a stored summary refreshed after each sync.
WHOLE_LIST_MS = 600
WHOLE_LIST = {"customers", "customers who owe, most first"}
TRIES = 5

SEED = """
INSERT INTO customers (tenant_id, display_name, billing_city, billing_region, balance, active)
SELECT :t, 'Customer ' || i || CASE WHEN i % 97 = 0 THEN ' Haulage' ELSE ' Freight' END,
       (ARRAY['Milton', 'Regina', 'Montréal', 'Thunder Bay'])[1 + i % 4], 'ON',
       CASE WHEN i % 5 = 0 THEN i % 3000 ELSE 0 END, i % 50 <> 0
FROM generate_series(1, 10000) AS i;

INSERT INTO items (tenant_id, name, sku, type, unit_price, purchase_cost, qty_on_hand,
                   reorder_point)
SELECT :t, (ARRAY['Brake chamber', 'Air filter', 'Slack adjuster', 'Brake drum', 'Lube filter'])
           [1 + i % 5] || ' ' || i,
       (ARRAY['BC', 'AF', 'SL', 'DT', 'LF'])[1 + i % 5] || '-' || i, 'inventory',
       10 + i % 400, 5 + i % 200, i % 60, 10
FROM generate_series(1, 20000) AS i;

INSERT INTO sales_documents (tenant_id, doc_type, doc_number, customer_id, txn_date, due_date,
                             total, balance)
SELECT :t, CASE WHEN i % 10 = 0 THEN 'sales_receipt' ELSE 'invoice' END::sales_doc_type,
       (100000 + i)::text, c.id, current_date - (i % 1100), current_date - (i % 1100) + 30,
       300, CASE WHEN i % 7 = 0 THEN 300 ELSE 0 END
FROM generate_series(1, 40000) AS i
JOIN (SELECT id, row_number() OVER (ORDER BY id) AS n FROM customers) c ON c.n = 1 + i % 10000;

INSERT INTO sales_lines (tenant_id, document_id, line_num, item_id, description, qty,
                         unit_price, amount)
SELECT :t, d.id, k, p.id, 'Part', 1 + k, 100, 100 * (1 + k)
FROM (SELECT id, row_number() OVER (ORDER BY id) AS n FROM sales_documents) d
CROSS JOIN generate_series(1, 3) AS k
JOIN (SELECT id, row_number() OVER (ORDER BY id) AS n FROM items) p
  ON p.n = 1 + (d.n * 7 + k * 13) % 20000;

INSERT INTO vendors (tenant_id, display_name, balance)
SELECT :t, 'Supplier ' || i, i % 900 FROM generate_series(1, 300) AS i;

INSERT INTO purchase_documents (tenant_id, doc_type, doc_number, vendor_id, txn_date, due_date,
                                total, balance)
SELECT :t, CASE WHEN i % 3 = 0 THEN 'expense' ELSE 'bill' END::purchase_doc_type, 'B' || i,
       v.id, current_date - (i % 1100), current_date - (i % 1100) + 30, 500,
       CASE WHEN i % 3 <> 0 AND i % 4 = 0 THEN 500 ELSE 0 END
FROM generate_series(1, 12000) AS i
JOIN (SELECT id, row_number() OVER (ORDER BY id) AS n FROM vendors) v ON v.n = 1 + i % 300;

INSERT INTO payments (tenant_id, payment_type, customer_id, txn_date, total)
SELECT :t, 'customer_payment', c.id, current_date - (i % 1100), 250
FROM generate_series(1, 12000) AS i
JOIN (SELECT id, row_number() OVER (ORDER BY id) AS n FROM customers) c ON c.n = 1 + i % 10000;
"""


@pytest.fixture
def busy(company: Company) -> SignedIn:
    owner = owner_with_2fa(company)
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        for statement in SEED.split(";\n"):
            if statement.strip():
                conn.execute(text(statement), {"t": company.tenant_id})
    with company.admin.begin() as conn:  # fresh statistics, as autovacuum would keep them
        conn.exec_driver_sql("ANALYZE")
    return owner


def timed(fn: Callable[[], object]) -> float:
    fn()  # warm up: first-call costs (plans, pools) aren't what people wait for each time
    runs = []
    for _ in range(TRIES):
        started = time.perf_counter()
        fn()
        runs.append((time.perf_counter() - started) * 1000)
    return statistics.median(runs)


def test_every_screen_answers_quickly_with_a_busy_company(busy: SignedIn, company: Company) -> None:
    c = busy.client
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        customer = conn.execute(
            text("SELECT id FROM customers WHERE display_name = 'Customer 97 Haulage'")
        ).scalar_one()
        part = conn.execute(text("SELECT id FROM items WHERE sku = 'BC-5'")).scalar_one()

    calls = {
        "dashboard": "/api/dashboard",
        "money today": "/api/money/today",
        "money, 30 days": "/api/money/daily",
        "money, a year": "/api/money/daily?from=2026-01-01&to=2026-12-31",
        "bills due": "/api/money/bills?within_days=30",
        "who owes": "/api/money/receivables",
        "revenue, 3 years": "/api/money/revenue?months=36",
        "search bar": "/api/search?q=haul",
        "search bar, part number typed loosely": "/api/search?q=bc%205",
        "customers": "/api/customers",
        "customers, searched": "/api/customers?q=haulage",
        "customers who owe, most first": "/api/customers?filter=owes&sort=owes",
        "one customer": f"/api/customers/{customer}",
        "customer's invoices": f"/api/customers/{customer}/invoices",
        "customer's invoices with a part": f"/api/customers/{customer}/invoices?part=bc5",
        "parts": "/api/parts",
        "parts, searched": "/api/parts?q=brake%20chamber",
        "parts, typo": "/api/parts?q=brak%20chamer",
        "parts running low": "/api/parts?low_stock=true",
        "one part": f"/api/parts/{part}",
        "what each customer paid for a part": f"/api/parts/{part}/prices",
    }
    results = {}
    for name, path in calls.items():

        def get(path: str = path) -> None:
            r = c.get(path)
            assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:200]}"

        results[name] = timed(get)
    ranked = sorted(results.items(), key=lambda x: -x[1])
    report = "\n".join(f"{ms:7.1f} ms  {name}" for name, ms in ranked)
    print(report)
    slow = {
        name: round(ms)
        for name, ms in results.items()
        if ms > (WHOLE_LIST_MS if name in WHOLE_LIST else BUDGET_MS)
    }
    assert slow == {}, report
