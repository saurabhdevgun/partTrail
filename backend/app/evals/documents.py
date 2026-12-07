"""Sample documents with what they really say, and how close a reading came.

The samples are made here rather than stored (photos and PDFs drawn from text), so they are
small, change with the code, and hold no one's real data. Each has the truth a person would
read off it, and the form a perfect reader would fill in (the AI's reply in the CI test that
checks the scoring itself).
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from app.documents.classify import classify
from app.documents.drafts import BillDraft, ExpenseDraft, InventoryDraft, InvoiceDraft
from app.documents.extract import Extracted

D = Decimal


@dataclass(frozen=True)
class Truth:
    kind: str
    party: str | None  # the vendor (expense, bill) or customer (invoice)
    date: date | None
    total: Decimal | None
    doc_number: str | None
    lines: int
    parts: tuple[str, ...] = ()


@dataclass(frozen=True)
class Sample:
    filename: str
    file_type: str
    data: bytes
    truth: Truth
    form: dict[str, Any] = field(default_factory=dict)  # a perfect reader's answer


# ---------------------------------------------------------------------------------------------
# Making files
# ---------------------------------------------------------------------------------------------


def picture(lines: list[str], fmt: str = "JPEG", size: tuple[int, int] = (1000, 900)) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=34)
    for i, line in enumerate(lines):
        draw.text((40, 40 + i * 64), line, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format=fmt)
    return out.getvalue()


def text_pdf(lines: list[str]) -> bytes:
    """A one-page PDF with a real text layer, as accounting software makes them."""
    stream = (
        "BT /F1 12 Tf 60 740 Td 16 TL "
        + " ".join("(" + line.replace("(", r"\(").replace(")", r"\)") + ") '" for line in lines)
        + " ET"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    )
    return out.getvalue()


def scanned_pdf(lines: list[str]) -> bytes:
    """A PDF that is only a picture of the page, as a scanner makes them."""
    from PIL import Image

    out = io.BytesIO()
    Image.open(io.BytesIO(picture(lines, "PNG", (1275, 1100)))).save(
        out, format="PDF", resolution=150
    )
    return out.getvalue()


def workbook(rows: list[list[Any]]) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    assert sheet is not None  # noqa: S101 - a new workbook always has one sheet
    for row in rows:
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------------------------
# The samples
# ---------------------------------------------------------------------------------------------


def samples() -> list[Sample]:
    return [
        Sample(
            "petro-canada-dec04.jpg",
            "jpeg",
            picture([
                "PETRO-CANADA",
                "Hwy 401 Milton ON",
                "2026-12-04 07:42",
                "Receipt # 48213",
                "DIESEL 148.2L      238.60",
                "HST 13%             31.02",
                "TOTAL              269.62",
                "VISA **** 4417  APPROVED",
            ]),
            Truth("expense", "Petro-Canada", date(2026, 12, 4), D("269.62"), "48213", 1),
            {"vendor": "Petro-Canada", "date": "2026-12-04", "doc_number": "48213",
             "payment": "card", "tax_inclusive": True, "total": 269.62,
             "lines": [{"description": "Diesel 148.2 L", "amount": 269.62}]},
        ),
        Sample(
            "IMG_2041.png",
            "png",
            picture([
                "THE BRASS RAIL DINER",
                "Thank you for dining with us",
                "Nov 28, 2026  12:31",
                "Order # 5531",
                "2 Club sandwich      31.80",
                "3 Soup of the day    25.50",
                "4 Coffee             13.00",
                "HST 13%               9.14",
                "TOTAL                79.44",
                "MASTERCARD  APPROVED",
            ], "PNG"),
            Truth("expense", "The Brass Rail Diner", date(2026, 11, 28), D("79.44"), "5531", 1),
            {"vendor": "The Brass Rail Diner", "date": "2026-11-28", "doc_number": "5531",
             "payment": "card", "tax_inclusive": True, "total": 79.44,
             "lines": [{"description": "Crew lunch", "amount": 79.44}]},
        ),
        Sample(
            "fleetline-inv-8812.pdf",
            "pdf",
            text_pdf([
                "FLEETLINE SUPPLY",
                "INVOICE",
                "Invoice # INV-8812",
                "Date: 2026-11-28",
                "Due date: 2026-12-28",
                "Bill to: Northline Truck Parts",
                "BC-3030  Brake chamber 30/30   4 x 52.00    208.00",
                "AF-11    Air filter           10 x 12.00    120.00",
                "Freight                                      45.00",
                "Subtotal                                    373.00",
                "HST 13%                                      48.49",
                "TOTAL                                       421.49",
            ]),
            Truth("bill", "Fleetline Supply", date(2026, 11, 28), D("421.49"), "INV-8812", 3,
                  ("BC-3030", "AF-11")),
            {"vendor": "Fleetline Supply", "date": "2026-11-28", "due_date": "2026-12-28",
             "doc_number": "INV-8812", "tax_inclusive": False, "total": 421.49,
             "lines": [
                 {"part_number": "BC-3030", "description": "Brake chamber 30/30", "qty": 4,
                  "unit_price": 52.00, "amount": 208.00},
                 {"part_number": "AF-11", "description": "Air filter", "qty": 10,
                  "unit_price": 12.00, "amount": 120.00},
                 {"description": "Freight", "amount": 45.00},
             ]},
        ),
        Sample(
            "northern-axle-scan.pdf",
            "pdf",
            scanned_pdf([
                "NORTHERN AXLE CO",
                "Bill # NA-5",
                "Date 2026-12-01",
                "Terms: Net 20",
                "Axle assembly  1 x 3433.63",
                "HST 13%   446.37",
                "AMOUNT DUE  3880.00",
            ]),
            Truth("bill", "Northern Axle Co", date(2026, 12, 1), D("3880.00"), "NA-5", 1),
            {"vendor": "Northern Axle Co", "date": "2026-12-01", "due_date": "2026-12-21",
             "doc_number": "NA-5", "tax_inclusive": False, "total": 3880.00,
             "lines": [{"description": "Axle assembly", "qty": 1, "unit_price": 3433.63,
                        "amount": 3433.63}]},
        ),
        Sample(
            "ridgeway-po-778.pdf",
            "pdf",
            text_pdf([
                "PURCHASE ORDER",
                "PO # PO-778",
                "From: Ridgeway Haulage, Milton ON",
                "Date: 2026-12-01",
                "Please supply:",
                "BC-3030  Brake chamber 30/30   qty 2  @ 89.50",
                "DT-9     Brake drum            qty 1  @ 310.00",
                "TOTAL  489.00",
            ]),
            Truth("invoice", "Ridgeway Haulage", date(2026, 12, 1), D("489.00"), "PO-778", 2,
                  ("BC-3030", "DT-9")),
            {"customer": "Ridgeway Haulage", "date": "2026-12-01", "doc_number": "PO-778",
             "tax_inclusive": False, "total": 489.00,
             "lines": [
                 {"part_number": "BC-3030", "description": "Brake chamber 30/30", "qty": 2,
                  "unit_price": 89.50},
                 {"part_number": "DT-9", "description": "Brake drum", "qty": 1,
                  "unit_price": 310.00},
             ]},
        ),
        Sample(
            "stock-count-nov.xlsx",
            "xlsx",
            workbook([
                ["Part #", "Name", "Qty on hand", "Unit cost", "List price"],
                ["BC-3030", "Brake chamber 30/30", 2, 52, 89.5],
                ["KP-14", "King pin kit", 6, 45, 79],
                ["MF-2", "Mud flap", 20, 8, 15],
                ["AD-9", "Air dryer", 2, 150, 210],
            ]),
            Truth("inventory", None, None, None, None, 4, ("BC-3030", "KP-14", "MF-2", "AD-9")),
            {"date": None, "parts": [
                {"part_number": "BC-3030", "name": "Brake chamber 30/30", "qty": 2,
                 "unit_cost": 52, "list_price": 89.5},
                {"part_number": "KP-14", "name": "King pin kit", "qty": 6, "unit_cost": 45,
                 "list_price": 79},
                {"part_number": "MF-2", "name": "Mud flap", "qty": 20, "unit_cost": 8,
                 "list_price": 15},
                {"part_number": "AD-9", "name": "Air dryer", "qty": 2, "unit_cost": 150,
                 "list_price": 210},
            ]},
        ),
        Sample(
            "new-parts.csv",
            "csv",
            b"sku,description,qty,cost,price\nHL-7,Headlamp LED,4,38.00,65.00\n"
            b"TL-3,Tail light,8,14.50,29.00\n",
            Truth("inventory", None, None, None, None, 2, ("HL-7", "TL-3")),
            {"date": None, "parts": [
                {"part_number": "HL-7", "name": "Headlamp LED", "qty": 4, "unit_cost": 38,
                 "list_price": 65},
                {"part_number": "TL-3", "name": "Tail light", "qty": 8, "unit_cost": 14.5,
                 "list_price": 29},
            ]},
        ),
        Sample(
            "bell-statement-dec.pdf",
            "pdf",
            text_pdf([
                "Bell Canada",
                "Your monthly bill",
                "Bill date: 2026-12-02",
                "Invoice number: BELL-12",
                "Mobility - 2 lines            84.07",
                "HST 13%                       10.93",
                "Total due                     95.00",
                "Due by Dec 22, 2026",
            ]),
            Truth("bill", "Bell Canada", date(2026, 12, 2), D("95.00"), "BELL-12", 1),
            {"vendor": "Bell Canada", "date": "2026-12-02", "due_date": "2026-12-22",
             "doc_number": "BELL-12", "tax_inclusive": False, "total": 95.00,
             "lines": [{"description": "Mobility, 2 lines", "amount": 84.07}]},
        ),
    ]  # fmt: skip


# ---------------------------------------------------------------------------------------------
# Reading without AI: what kind, and the figures found
# ---------------------------------------------------------------------------------------------


def _amount(text: str) -> Decimal | None:
    cleaned = text.replace("$", "").replace(" ", "").replace(",", "")
    try:
        return Decimal(cleaned)
    except ArithmeticError:
        return None


@dataclass(frozen=True)
class ReadScore:
    filename: str
    kind_wanted: str
    kind_found: str
    total_found: bool | None  # None: the document has no total to find
    number_found: bool | None

    @property
    def kind_ok(self) -> bool:
        return self.kind_wanted == self.kind_found


def score_reading(
    sample: Sample, found: Extracted, vendors: list[str], customers: list[str]
) -> ReadScore:
    result = classify(sample.filename, found, vendors, customers)
    truth = sample.truth
    totals = [_amount(t["amount"]) for t in result.hints.get("totals", [])]
    numbers = [n["value"].upper() for n in result.hints.get("numbers", [])]
    return ReadScore(
        sample.filename,
        truth.kind,
        result.guess,
        None if truth.total is None else truth.total in totals,
        None if truth.doc_number is None else truth.doc_number.upper() in numbers,
    )


# ---------------------------------------------------------------------------------------------
# Reading with AI: how much of the draft is right
# ---------------------------------------------------------------------------------------------

AnyDraft = ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft
FIELDS = ("party", "date", "total", "doc_number", "lines", "parts")


def _norm(value: str | None) -> str:
    return "".join(ch for ch in (value or "").upper() if ch.isalnum())


def score_draft(
    sample: Sample, draft: AnyDraft, names: dict[Any, str], part_numbers: dict[Any, str]
) -> dict[str, bool]:
    """Field by field: right or not. `names` and `part_numbers` turn the draft's ids back into
    what they stand for. Fields a document doesn't have (a stock list's total) aren't scored."""
    truth = sample.truth
    scores: dict[str, bool] = {}
    if isinstance(draft, InventoryDraft):
        found = [
            _norm(part_numbers.get(p.existing_item_id) if p.existing_item_id else p.part_number)
            for p in draft.parts
        ]
        scores["lines"] = len(draft.parts) == truth.lines
        scores["parts"] = sorted(found) == sorted(_norm(p) for p in truth.parts)
        return scores
    party = draft.customer if isinstance(draft, InvoiceDraft) else draft.vendor
    party_name = names.get(party.id, "") if party.id else party.name
    scores["party"] = _norm(party_name) == _norm(truth.party)
    scores["date"] = draft.date == truth.date
    scores["total"] = draft.total is not None and abs(draft.total - (truth.total or D(0))) <= D(
        "0.01"
    )
    scores["doc_number"] = _norm(draft.doc_number) == _norm(truth.doc_number)
    item_lines = [] if isinstance(draft, ExpenseDraft) else draft.item_lines
    account_lines = [] if isinstance(draft, InvoiceDraft) else draft.lines
    scores["lines"] = len(item_lines) + len(account_lines) == truth.lines
    if truth.parts:
        found = [
            _norm(part_numbers.get(line.item_id) if line.item_id else line.part_number)
            for line in item_lines
        ]
        scores["parts"] = sorted(found) == sorted(_norm(p) for p in truth.parts)
    return scores
