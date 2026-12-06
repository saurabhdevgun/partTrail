"""A first guess at what a document is, and the handy bits in it, without AI.

Guesses:
    expense    a receipt for something already paid (fuel, supplies, a lunch)
    bill       a supplier's bill to pay later
    invoice    a sale to a customer (an order or quote to turn into an invoice)
    inventory  a stock list, count, price list or packing slip
    unknown    not enough to go on

Each guess comes with plain reasons ("the file name says receipt", "it names your supplier
Axle World") so the person can see why, and change it. Hints are raw text found by simple
patterns (dates, totals, document numbers, tax numbers); Day 16's AI reading decides what they
mean. Nothing here is final: every document is confirmed by a person before anything is saved
to QuickBooks.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from app.documents.extract import Extracted

Guess = Literal["expense", "bill", "invoice", "inventory", "unknown"]
KINDS: tuple[Guess, ...] = ("expense", "bill", "invoice", "inventory")

_FILENAME_WORDS: dict[Guess, tuple[str, ...]] = {
    "expense": ("receipt", "receipts", "rcpt", "recu", "reçu", "till", "pos"),
    "bill": ("bill", "bills", "vendor", "supplier", "payable", "facture"),
    "invoice": ("quote", "quotation", "estimate", "order", "salesorder", "so"),
    "inventory": (
        "stock", "inventory", "count", "pricelist", "catalog", "catalogue", "parts",
        "packing", "packingslip", "slip", "receiving",
    ),
}  # fmt: skip

_TEXT_SIGNS: dict[Guess, tuple[tuple[str, str], ...]] = {
    "expense": (
        (r"\breceipt\b|\breçu\b", "it says receipt"),
        (r"\b(visa|mastercard|amex|debit|interac)\b", "it shows a card payment"),
        (r"\b(approved|auth(orization)? code|change due|cash tendered)\b", "it shows a payment"),
        (r"thank you for (shopping|your purchase|visiting)", "it thanks you for shopping"),
    ),
    "bill": (
        (r"\b(amount|balance) due\b", "it shows an amount due"),
        (r"\b(due date|payment due|net \d{1,2})\b", "it has payment terms"),
        (r"\bremit(tance)? to\b", "it asks for payment to be sent"),
        (r"\bbill to\b|\bsold to\b", "it is addressed to you"),
    ),
    "invoice": (
        (r"\b(quote|quotation|estimate|sales order|purchase order)\b", "it is an order or quote"),
        (r"\bship to\b", "it has a delivery address"),
    ),
    "inventory": (
        (r"\bpacking (slip|list)\b", "it is a packing slip"),
        (r"\b(qty|quantity) (on hand|shipped|received)\b", "it lists quantities"),
        (r"\bprice list\b", "it is a price list"),
    ),
}

_HEADER_SIGNS: dict[Guess, tuple[str, ...]] = {
    "inventory": ("sku", "part", "part number", "part #", "item", "qty", "quantity", "on hand",
                  "stock", "cost", "unit cost", "price", "list price", "reorder"),
    "expense": ("merchant", "vendor", "payee", "category", "amount", "date", "receipt"),
}  # fmt: skip

_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = re.compile(
    rf"\b(20\d{{2}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}[-/.](20)?\d{{2}}"
    rf"|{_MONTH} \d{{1,2}},? 20\d{{2}}|\d{{1,2}} {_MONTH},? 20\d{{2}})\b",
    re.IGNORECASE,
)
_AMOUNT = r"\$?\s?-?(\d{1,3}(?:[ ,]\d{3})*|\d+)[.,]\d{2}\b"
_TOTAL = re.compile(
    rf"^(?P<label>(grand |invoice |amount |balance )?(total|amount due|balance due|net due)"
    rf"[^\n\d$]{{0,20}})(?P<amount>{_AMOUNT})",
    re.IGNORECASE | re.MULTILINE,
)
_TAX = re.compile(
    rf"^(?P<label>(gst|hst|pst|qst|tps|tvq|tax)[^\n$]{{0,15}}?)(?P<amount>{_AMOUNT})\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_NUMBER = re.compile(
    r"\b(?P<label>invoice|inv|receipt|bill|order|po|quote|transaction|trans)\.?\s*"
    r"(#|no\.?|number|num)\s*:?\s*(?P<value>[A-Z0-9][A-Z0-9-]{2,19})\b",
    re.IGNORECASE,
)
_BUSINESS_NUMBER = re.compile(r"\b(\d{9})\s?(RT|RP)\s?(\d{4})\b")


@dataclass
class Result:
    guess: Guess
    confidence: Literal["high", "medium", "low"]
    reasons: list[str] = field(default_factory=list)
    hints: dict[str, list[Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "guess": self.guess,
            "confidence": self.confidence,
            "reasons": self.reasons,
            "hints": self.hints,
        }


def _words(filename: str) -> set[str]:
    stem = filename.rsplit(".", 1)[0].lower()
    parts = set(re.split(r"[^a-zà-ÿ0-9]+", stem))
    return parts | {stem.replace(" ", "").replace("_", "").replace("-", "")}


def _mentions(text: str, names: Iterable[str]) -> str | None:
    lowered = text.lower()
    for name in sorted({n for n in names if n and len(n) >= 4}, key=len, reverse=True):
        if re.search(rf"(?<![\w]){re.escape(name.lower())}(?![\w])", lowered):
            return name
    return None


def classify(
    filename: str,
    found: Extracted,
    vendors: Iterable[str] = (),
    customers: Iterable[str] = (),
) -> Result:
    points: dict[Guess, int] = dict.fromkeys(KINDS, 0)
    reasons: dict[Guess, list[str]] = {k: [] for k in KINDS}

    def add(kind: Guess, weight: int, reason: str) -> None:
        points[kind] += weight
        reasons[kind].append(reason)

    words = _words(filename)
    for kind, keys in _FILENAME_WORDS.items():
        hit = next((k for k in keys if k in words), None)
        if hit:
            add(kind, 2, f"the file name says {hit!r}")
    if "invoice" in words or "inv" in words:
        # Ours or a supplier's? Decided below by whose name is in it.
        add("bill", 1, "the file name says 'invoice'")

    text = found.text
    if found.table:
        header = [c.lower() for c in found.table[0]]
        for kind, cols in _HEADER_SIGNS.items():
            matched = [c for c in header if c in cols]
            if len(matched) >= 2:
                add(kind, len(matched), f"its columns include {', '.join(matched[:3])}")
        text = "\n".join(" ".join(row) for row in found.table[:200])

    for kind, signs in _TEXT_SIGNS.items():
        for pattern, reason in signs:
            if re.search(pattern, text, re.IGNORECASE):
                add(kind, 1, reason)
    vendor = _mentions(text, vendors)
    if vendor:
        add("bill", 2, f"it names your supplier {vendor}")
        add("expense", 1, f"it names your supplier {vendor}")
    customer = _mentions(text, customers)
    if customer:
        add("invoice", 2, f"it names your customer {customer}")

    ranked = sorted(KINDS, key=lambda k: points[k], reverse=True)
    best, second = ranked[0], ranked[1]
    lead = points[best] - points[second]
    if points[best] < 2 or lead == 0:
        result = Result("unknown", "low", [])
    else:
        confidence: Literal["high", "medium", "low"] = (
            "high" if points[best] >= 4 and lead >= 2 else "medium" if lead >= 2 else "low"
        )
        result = Result(best, confidence, reasons[best])
    result.hints = hints(text)
    return result


def hints(text: str) -> dict[str, list[Any]]:
    def unique(values: Iterable[str], limit: int = 5) -> list[str]:
        out: list[str] = []
        for v in values:
            v = v.strip()
            if v and v not in out:
                out.append(v)
        return out[:limit]

    return {
        "dates": unique(m.group(0) for m in _DATE.finditer(text)),
        "totals": [
            {"label": m.group("label").strip(" :.-"), "amount": m.group("amount").strip()}
            for m in _TOTAL.finditer(text)
        ][:5],
        "taxes": [
            {"label": m.group("label").strip(" :.-"), "amount": m.group("amount").strip()}
            for m in _TAX.finditer(text)
        ][:5],
        "numbers": [
            {"label": m.group("label").lower(), "value": m.group("value")}
            for m in _NUMBER.finditer(text)
        ][:5],
        "business_numbers": unique(" ".join(m.groups()) for m in _BUSINESS_NUMBER.finditer(text)),
    }
