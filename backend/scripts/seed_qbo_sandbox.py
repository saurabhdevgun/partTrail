"""Fill a connected Intuit **sandbox** company with made-up truck-parts data to test with.

    set -a; source ../.env; set +a
    .venv/bin/python scripts/seed_qbo_sandbox.py --slug acme-trucks            # write it
    .venv/bin/python scripts/seed_qbo_sandbox.py --slug acme-trucks --dry-run  # only show it

It uses the company's own QuickBooks connection (connect it in Settings first) and writes:
truck-part suppliers, fleet customers, inventory parts with real-looking part numbers (some
running low), bills from the suppliers (some due this week, some overdue) and invoices to the
customers at differing prices, so the dashboard, Parts and price history all have something
to show. Then run `python -m app.cli sync-changes --slug <slug>` to bring it into PartTrail.

Safe to run again: everything is found by name or by its SEED- document number first, so
nothing is made twice. It refuses to run against anything but a sandbox connection.
All names are invented; none is a real business.
"""

from __future__ import annotations

import argparse
import random
import sys
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from backend/

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.companies import CompanyDatabases, Directory  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.db.session import make_engine, tenant_transaction  # noqa: E402
from app.quickbooks import importer  # noqa: E402
from app.quickbooks.client import QboClient  # noqa: E402
from app.quickbooks.oauth import IntuitOAuth  # noqa: E402
from app.security import build_cipher  # noqa: E402

SEED = uuid.UUID("5eed0000-7a75-4c1d-9a2b-000000000001")  # makes request ids repeatable

VENDORS = [
    "Northline Truck Parts Supply",
    "Great Lakes Brake & Air",
    "Prairie Diesel Components",
    "Ironbridge Electrical Wholesale",
]

CUSTOMERS = [
    "Ridgeway Haulage",
    "Maple Corridor Freight",
    "Summit Line Logistics",
    "Kawartha Fleet Services",
    "Bluewater Tank Lines",
]


@dataclass(frozen=True)
class Part:
    sku: str
    name: str
    cost: float  # what we pay the supplier
    price: float  # list price to customers
    on_hand: int
    reorder_at: int
    vendor: int  # index into VENDORS


PARTS = [
    Part("BC-3030", "Spring brake chamber 30/30", 62.00, 100.00, 2, 6, 1),
    Part("BC-2430", "Spring brake chamber 24/30", 58.50, 94.00, 9, 6, 1),
    Part("SL-221", "Automatic slack adjuster 5.5in", 41.25, 72.00, 3, 4, 1),
    Part("AD-9", "Air dryer cartridge", 38.00, 64.00, 20, 8, 1),
    Part("BS-4707Q", "Brake shoe kit 16.5 x 7", 54.00, 89.00, 14, 6, 1),
    Part("BD-1652", "Brake drum 16.5 x 7", 96.00, 158.00, 5, 4, 0),
    Part("GH-1032", "Glad hand coupler, emergency", 6.10, 12.50, 40, 15, 1),
    Part("AH-1515", "Coiled air hose 15 ft", 18.75, 34.00, 11, 10, 1),
    Part("FF-5320", "Fuel filter, spin-on", 11.40, 21.00, 36, 20, 2),
    Part("OF-2211", "Oil filter, full flow", 9.80, 18.50, 48, 20, 2),
    Part("AF-1890", "Air filter element, radial seal", 42.00, 71.00, 7, 8, 2),
    Part("WP-7720", "Water pump with gasket", 118.00, 189.00, 4, 2, 2),
    Part("ST-1100", "Starter motor 12V 12-tooth", 165.00, 269.00, 3, 2, 3),
    Part("AL-160", "Alternator 160A", 142.00, 235.00, 1, 2, 3),
    Part("BT-31", "Group 31 battery, 925 CCA", 128.00, 199.00, 12, 6, 3),
    Part("LT-2050", "LED stop/turn/tail lamp 4in", 14.20, 27.00, 30, 12, 3),
    Part("HL-8800", "LED headlamp assembly", 74.00, 129.00, 6, 4, 3),
    Part("WB-3622", "Wheel bearing kit, drive axle", 47.50, 82.00, 10, 6, 0),
    Part("KP-1157", "King pin kit, steer axle", 88.00, 149.00, 2, 3, 0),
    Part("TR-2955", "Tie rod end, left hand", 36.00, 62.00, 8, 4, 0),
    Part("FW-75", "Fifth wheel lock rebuild kit", 59.00, 98.00, 5, 3, 0),
    Part("MF-4410", "Mud flap 24 x 30, plain", 13.00, 24.00, 26, 10, 0),
]


def q(value: str) -> str:
    """A string inside a QuickBooks query: backslash-escape quotes."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def request_id(realm: str, kind: str, key: str) -> str:
    return str(uuid.uuid5(SEED, f"{realm}:{kind}:{key}"))


class Seeder:
    def __init__(self, client: QboClient, dry_run: bool) -> None:
        self.client = client
        self.dry_run = dry_run
        self.made: dict[str, int] = {}
        self.found: dict[str, int] = {}

    def _count(self, bucket: dict[str, int], entity: str) -> None:
        bucket[entity] = bucket.get(entity, 0) + 1

    def find(self, entity: str, field: str, value: str) -> str | None:
        # QuickBooks' query language, not SQL; entity and field are fixed names from this file.
        rows = self.client.query(f"SELECT Id FROM {entity} WHERE {field} = '{q(value)}'")  # noqa: S608
        return str(rows[0]["Id"]) if rows else None

    def ensure(self, entity: str, field: str, value: str, body: dict[str, Any]) -> str:
        found = self.find(entity, field, value)
        if found:
            self._count(self.found, entity)
            return found
        self._count(self.made, entity)
        if self.dry_run:
            return f"(new {entity})"
        record = self.client.create(entity, body, request_id(self.client.realm_id, entity, value))
        return str(record["Id"])

    def account(self, account_type: str, sub_type: str, name: str = "") -> str:
        """An account of this type and detail type (QuickBooks insists on both for inventory
        parts), the one called `name` if there is one."""
        rows = self.client.query(
            f"SELECT Id, Name, AccountSubType FROM Account WHERE AccountType = '{q(account_type)}'"  # noqa: S608
        )
        fits = [r for r in rows if r.get("AccountSubType") == sub_type]
        fits.sort(key=lambda r: r.get("Name") != name)
        if not fits:
            raise SystemExit(f"The sandbox has no {account_type} account of type {sub_type}.")
        return str(fits[0]["Id"])


def seed(client: QboClient, dry_run: bool) -> Seeder:
    s = Seeder(client, dry_run)
    rng = random.Random(42)  # noqa: S311 - test data: the same quantities and prices every run
    today = date.today()

    income = s.account("Income", "SalesOfProductIncome", "Sales of Product Income")
    cogs = s.account("Cost of Goods Sold", "SuppliesMaterialsCogs", "Cost of Goods Sold")
    asset = s.account("Other Current Asset", "Inventory", "Inventory Asset")
    # Canadian companies must put a GST/HST code on every sale (Ontario's 13% here); a US
    # sandbox has no such code and needs none.
    hst = s.find("TaxCode", "Name", "HST ON")

    vendors = [
        s.ensure("Vendor", "DisplayName", name, {"DisplayName": name, "CompanyName": name})
        for name in VENDORS
    ]
    customers = [
        s.ensure("Customer", "DisplayName", name, {"DisplayName": name, "CompanyName": name})
        for name in CUSTOMERS
    ]

    start = (today - timedelta(days=120)).isoformat()
    items: dict[str, str] = {}
    for p in PARTS:
        items[p.sku] = s.ensure(
            "Item",
            "Name",
            p.name,  # shown beside the part number, and what typo-tolerant search matches
            {
                "Name": p.name,
                "Sku": p.sku,
                "Description": p.name,
                "PurchaseDesc": p.name,
                "Type": "Inventory",
                "TrackQtyOnHand": True,
                "QtyOnHand": p.on_hand,
                "ReorderPoint": p.reorder_at,
                "InvStartDate": start,
                "UnitPrice": p.price,
                "PurchaseCost": p.cost,
                "IncomeAccountRef": {"value": income},
                "ExpenseAccountRef": {"value": cogs},
                "AssetAccountRef": {"value": asset},
            },
        )

    def line(detail: str, p: Part, qty: int, unit: float, tax: str | None = None) -> dict[str, Any]:
        fields: dict[str, Any] = {"ItemRef": {"value": items[p.sku]}, "Qty": qty, "UnitPrice": unit}
        if tax:
            fields["TaxCodeRef"] = {"value": tax}
        return {
            "DetailType": detail,
            "Amount": round(qty * unit, 2),
            "Description": p.name,
            detail: fields,
        }

    # Bills: one restock per supplier every few weeks. Net 30, so the newest are due soon,
    # a couple this week, and the oldest are overdue.
    for n, days_ago in enumerate([95, 80, 62, 47, 33, 27, 24, 12, 5], start=1):
        v = (n - 1) % len(VENDORS)
        stock = [p for p in PARTS if p.vendor == v]
        picked = rng.sample(stock, k=min(len(stock), rng.randint(2, 4)))
        txn = today - timedelta(days=days_ago)
        doc = f"SEED-B-{n:03d}"
        s.ensure(
            "Bill",
            "DocNumber",
            doc,
            {
                "DocNumber": doc,
                "VendorRef": {"value": vendors[v]},
                "TxnDate": txn.isoformat(),
                "DueDate": (txn + timedelta(days=30)).isoformat(),
                "PrivateNote": "Test data from seed_qbo_sandbox.py",
                "Line": [
                    line("ItemBasedExpenseLineDetail", p, rng.randint(4, 12), p.cost)
                    for p in picked
                ],
            },
        )

    # Invoices: each customer gets its own price on a part (a fleet discount or a rush
    # price), and prices drift a little over time, for the price history screens.
    discount = {c: rng.choice([0.0, 0.05, 0.08, 0.12]) for c in range(len(CUSTOMERS))}
    for n in range(1, 19):
        c = rng.randrange(len(CUSTOMERS))
        days_ago = rng.randint(2, 110)
        txn = today - timedelta(days=days_ago)
        drift = 1 + (110 - days_ago) * 0.0004  # later sales a touch dearer
        picked = rng.sample(PARTS, k=rng.randint(1, 4))
        doc = f"SEED-I-{n:03d}"
        invoice: dict[str, Any] = {
            "DocNumber": doc,
            "CustomerRef": {"value": customers[c]},
            "TxnDate": txn.isoformat(),
            "DueDate": (txn + timedelta(days=30)).isoformat(),
            "PrivateNote": "Test data from seed_qbo_sandbox.py",
            "Line": [
                line(
                    "SalesItemLineDetail",
                    p,
                    rng.randint(1, 4),
                    round(p.price * (1 - discount[c]) * drift, 2),
                    hst,
                )
                for p in picked
            ],
        }
        if hst:
            invoice["GlobalTaxCalculation"] = "TaxExcluded"  # prices before tax
        s.ensure("Invoice", "DocNumber", doc, invoice)
    return s


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--slug", required=True, help="the company's subdomain, e.g. acme-trucks")
    parser.add_argument("--dry-run", action="store_true", help="look, but write nothing")
    args = parser.parse_args()

    settings = Settings.from_env()
    if settings.qbo_environment != "sandbox":
        raise SystemExit("Refusing to run: PARTTRAIL_QBO_ENVIRONMENT is not 'sandbox'.")
    if not settings.qbo_configured:
        raise SystemExit("QuickBooks keys are not set: load .env first.")

    platform = make_engine(settings)
    databases = CompanyDatabases(settings)
    try:
        company = Directory(platform).by_slug(args.slug)
        if company is None:
            raise SystemExit(f"No company with subdomain {args.slug!r}.")
        engine = databases.engine(company)
        with tenant_transaction(engine, company.id) as conn:
            environment = conn.execute(
                text("SELECT environment FROM qbo_connections WHERE status = 'connected'")
            ).scalar()
        if environment is None:
            raise SystemExit("Connect QuickBooks for this company first (Settings > QuickBooks).")
        if environment != "sandbox":
            raise SystemExit("Refusing to run: this company is connected to real QuickBooks.")

        with httpx.Client(follow_redirects=False, timeout=60) as http:
            oauth = IntuitOAuth(
                http,
                settings.qbo_client_id,
                settings.qbo_client_secret.get_secret_value(),
                settings.qbo_callback_url,
            )
            client = importer.open_client(engine, build_cipher(settings), oauth, http, company.id)
            result = seed(client, args.dry_run)
    finally:
        databases.dispose_all()
        platform.dispose()

    verb = "Would create" if args.dry_run else "Created"
    for entity in ["Vendor", "Customer", "Item", "Bill", "Invoice"]:
        print(
            f"{entity:9} {verb.lower()}: {result.made.get(entity, 0):3}   "
            f"already there: {result.found.get(entity, 0):3}"
        )
    if not args.dry_run:
        print(f"\nNow bring it in:  .venv/bin/python -m app.cli sync-changes --slug {args.slug}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
