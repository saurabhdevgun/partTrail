"""Document intake without a database: file checks, reading (OCR, PDF, Excel, CSV), guesses."""

from __future__ import annotations

import io
import shutil
import subprocess
import zipfile
from typing import Any

import pytest

PIL = pytest.importorskip("PIL")
pytest.importorskip("openpyxl")
pytest.importorskip("pypdfium2")

from openpyxl import Workbook  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.documents import extract as ex  # noqa: E402
from app.documents.classify import classify, hints  # noqa: E402
from app.documents.extract import Extracted, OcrUnavailable, extract  # noqa: E402
from app.documents.sniff import MAX_BYTES, Unsupported, sniff  # noqa: E402

pytestmark = pytest.mark.unit
needs_ocr = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract missing")

RECEIPT = [
    "ESSO GAS BAR",
    "Receipt # 48213",
    "2026-11-21 14:32",
    "Diesel 82.4 L   $134.31",
    "GST 5%  $6.40",
    "TOTAL  $140.71",
    "VISA **** 4417  APPROVED",
]


def picture(lines: list[str], fmt: str = "JPEG", size: tuple[int, int] = (900, 700)) -> bytes:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=36)
    for i, line in enumerate(lines):
        draw.text((40, 40 + i * 80), line, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format=fmt)
    return out.getvalue()


def text_pdf(lines: list[str], pages: int = 1) -> bytes:
    """A small PDF with a real text layer (what accounting software produces)."""
    objects: list[bytes] = []
    kids = " ".join(f"{3 + i * 2} 0 R" for i in range(pages))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>".encode())
    font_id = 3 + pages * 2
    for _ in range(pages):
        content_id = len(objects) + 2
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        stream = (
            "BT /F1 14 Tf 72 720 Td 18 TL "
            + " ".join("(" + line.replace("(", r"\(").replace(")", r"\)") + ") '" for line in lines)
            + " ET"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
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


def workbook(rows: list[list[Any]], sheets: int = 1) -> bytes:
    book = Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    for i in range(1, sheets):
        book.create_sheet(f"Other {i}")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------------------------
# What the file is
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (picture(["x"], "JPEG"), "jpeg"),
        (picture(["x"], "PNG"), "png"),
        (picture(["x"], "WEBP"), "webp"),
        (picture(["x"], "TIFF"), "tiff"),
        (text_pdf(["x"]), "pdf"),
        (workbook([["a"]]), "xlsx"),
        (b"sku,qty\nBC-3030,4\n", "csv"),
        ("Pièce;Qté\nFrein;4\n".encode("cp1252"), "csv"),
        ("Pièce,Qté\n".encode() + "é".encode()[:1], "csv"),  # cut mid-character at the end
    ],
)
def test_files_are_known_by_their_bytes(data: bytes, expected: str) -> None:
    assert sniff(data) == expected


def _zip(names: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, body in names.items():
            z.writestr(name, body)
    return out.getvalue()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "empty"),
        (b"x" * (MAX_BYTES + 1), "up to 15 MB"),
        (b"\xd0\xcf\x11\xe0" + b"\x00" * 100, "Old Excel"),
        (_zip({"hello.txt": b"hi"}), "not other zip"),
        (
            _zip({"[Content_Types].xml": b"", "xl/workbook.xml": b"", "xl/vbaProject.bin": b""}),
            "macros",
        ),
        (b"PK\x03\x04 broken", "damaged"),
        (b"MZ\x90\x00\x03\x00\x00\x00", "Upload a photo"),  # a Windows program
        (bytes(range(256)) * 4, "Upload a photo"),
        (b"\x81\x8d\x8f\x90\x9d" * 100, "Upload a photo"),  # not text in either encoding
        (b"\x01\x02\x03\x04abc" * 100, "Upload a photo"),  # mostly control characters
    ],
)
def test_other_files_are_refused(data: bytes, message: str) -> None:
    with pytest.raises(Unsupported, match=message):
        sniff(data)


# ---------------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------------


@needs_ocr
def test_a_receipt_photo_is_read() -> None:
    found = extract(picture(RECEIPT), "jpeg")
    assert found.method == "ocr" and found.pages == 1
    assert "TOTAL" in found.text and "140.71" in found.text and "48213" in found.text


@needs_ocr
def test_a_small_rotated_photo_is_straightened_and_enlarged() -> None:
    image = Image.open(io.BytesIO(picture(RECEIPT[:3], size=(900, 300))))
    small = image.resize((450, 150)).rotate(90, expand=True)
    exif = small.getexif()
    exif[0x0112] = 6  # "rotate 90° clockwise to view": as a phone saves it
    out = io.BytesIO()
    small.save(out, format="JPEG", exif=exif)
    assert "ESSO" in extract(out.getvalue(), "jpeg").text


@needs_ocr
def test_a_scanned_pdf_is_read_with_ocr() -> None:
    out = io.BytesIO()
    Image.open(io.BytesIO(picture(RECEIPT))).save(out, format="PDF")
    found = extract(out.getvalue(), "pdf")
    assert found.method == "ocr" and "140.71" in found.text


def test_a_pdf_with_text_is_read_without_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "tesseract", lambda *_: pytest.fail("no OCR needed"))
    found = extract(
        text_pdf(["AXLE WORLD INC", "Invoice No: AW-5531", "Amount Due $917.56"]), "pdf"
    )
    assert found.method == "text" and found.pages == 1
    assert "Amount Due $917.56" in found.text


def test_long_pdfs_are_cut_with_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_PAGES", 2)
    found = extract(text_pdf(["A line long enough to count as real text"], pages=3), "pdf")
    assert found.pages == 3
    assert found.notes == ["Only the first 2 of 3 pages were read."]


def test_only_so_many_scanned_pages_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_OCR_PAGES", 1)
    monkeypatch.setattr(ex, "tesseract", lambda *_: "page text")
    found = extract(text_pdf([""], pages=3), "pdf")
    assert found.text == "page text"
    assert found.notes == ["Only the first 1 scanned pages were read."]


def test_broken_pdfs_are_explained() -> None:
    with pytest.raises(Unsupported, match="damaged"):
        extract(b"%PDF-1.4\nnot really", "pdf")


def test_empty_pdfs_are_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    import pypdfium2 as pdfium

    class Empty:
        def __init__(self, _data: bytes) -> None:
            pass

        def __len__(self) -> int:
            return 0

        def close(self) -> None:
            pass

    monkeypatch.setattr(pdfium, "PdfDocument", Empty)
    with pytest.raises(Unsupported, match="no pages"):
        extract(b"%PDF-1.7", "pdf")


def test_password_protected_pdfs_are_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    import pypdfium2 as pdfium

    def locked(_data: bytes) -> None:
        raise pdfium.PdfiumError("Failed to load document (PDFium: Incorrect password error).")

    monkeypatch.setattr(pdfium, "PdfDocument", locked)
    with pytest.raises(Unsupported, match="password"):
        extract(b"%PDF-1.7", "pdf")


def test_a_damaged_picture_is_explained() -> None:
    with pytest.raises(Unsupported, match="can't be opened"):
        extract(b"\xff\xd8\xff\xe0 not really a jpeg", "jpeg")


def test_huge_pictures_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_PIXELS", 1000)
    with pytest.raises(Unsupported, match="too large"):
        extract(picture(["x"]), "png")


@needs_ocr
def test_first_page_of_a_multipage_tiff() -> None:
    first = Image.open(io.BytesIO(picture(RECEIPT[:2])))
    second = Image.new("RGB", (900, 700), "white")
    out = io.BytesIO()
    first.save(out, format="TIFF", save_all=True, append_images=[second])
    assert "ESSO" in extract(out.getvalue(), "tiff").text


def test_spreadsheet_rows() -> None:
    found = extract(
        workbook(
            [
                ["SKU", "Description", "Qty on hand", "Unit cost", None],
                ["BC-3030", "Brake chamber", 4, 52.5, None],
                [None, None, None, None, None],
                ["AD-9", "Air dryer", 2.0, 210, None],
            ],
            sheets=2,
        ),
        "xlsx",
    )
    assert found.method == "sheet" and found.pages == 2
    assert found.table == [
        ["SKU", "Description", "Qty on hand", "Unit cost"],
        ["BC-3030", "Brake chamber", "4", "52.5"],
        ["AD-9", "Air dryer", "2", "210"],
    ]
    assert found.notes == ["Only the first sheet was read (2 sheets in the file)."]


def test_big_spreadsheets_are_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_ROWS", 2)
    monkeypatch.setattr(ex, "MAX_COLUMNS", 2)
    found = extract(workbook([["a", "b", "c"], ["1", "2", "3"], ["4", "5", "6"]]), "xlsx")
    assert found.table == [["a", "b"], ["1", "2"]]
    assert found.notes == [
        "Only the first 2 rows were read.",
        "Only the first 2 columns were read.",
    ]


def test_workbooks_that_unpack_too_big_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "MAX_ZIP_RATIO", 1)
    with pytest.raises(Unsupported, match="too large once opened"):
        extract(workbook([["a"] * 50] * 50), "xlsx")


def test_a_broken_workbook_is_explained() -> None:
    data = _zip({"[Content_Types].xml": b"<x/>", "xl/workbook.xml": b"not xml"})
    with pytest.raises(Unsupported, match="can't be opened"):
        extract(data, "xlsx")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"sku,qty\r\nBC-3030,4\r\n", [["sku", "qty"], ["BC-3030", "4"]]),
        (b"\xef\xbb\xbfsku;qty\nBC-3030;4\n", [["sku", "qty"], ["BC-3030", "4"]]),
        ("Pièce\tQté\nFrein\t4\n".encode("cp1252"), [["Pièce", "Qté"], ["Frein", "4"]]),
        (b"just one value", [["just one value"]]),
    ],
)
def test_csv_rows(data: bytes, expected: list[list[str]]) -> None:
    found = extract(data, "csv")
    assert found.method == "csv" and found.table == expected


class TestTesseract:
    def test_bad_language_names_never_reach_the_command(self) -> None:
        with pytest.raises(ValueError, match="bad OCR languages"):
            ex.tesseract(b"", "eng; rm -rf /")

    def test_missing_tesseract(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ex.shutil, "which", lambda _name: None)
        with pytest.raises(OcrUnavailable):
            ex.tesseract(b"", "eng")

    def test_too_slow(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ex.shutil, "which", lambda _name: "/bin/tesseract")

        def slow(*_a: object, **_k: object) -> None:
            raise subprocess.TimeoutExpired("tesseract", 60)

        monkeypatch.setattr(ex.subprocess, "run", slow)
        with pytest.raises(Unsupported, match="took too long"):
            ex.tesseract(b"", "eng")

    def test_tesseract_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ex.shutil, "which", lambda _name: "/bin/tesseract")
        monkeypatch.setattr(
            ex.subprocess,
            "run",
            lambda *_a, **_k: subprocess.CompletedProcess([], 1, b"", b"Failed loading language"),
        )
        with pytest.raises(OcrUnavailable, match="Failed loading language"):
            ex.tesseract(b"", "xyz")


def test_cells() -> None:
    cells = [ex._cell(None), ex._cell(2.0), ex._cell(2.5), ex._cell("  x  ")]
    assert cells == ["", "2", "2.5", "x"]


def test_extracted_as_dict() -> None:
    assert Extracted("csv", 1, "", [["a"]], ["n"]).to_dict() == {
        "method": "csv",
        "pages": 1,
        "text": "",
        "table": [["a"]],
        "notes": ["n"],
    }


# ---------------------------------------------------------------------------------------------
# The first guess
# ---------------------------------------------------------------------------------------------


def test_a_receipt_is_an_expense() -> None:
    found = Extracted("ocr", 1, "\n".join(RECEIPT))
    result = classify("IMG_2041.jpg", found)
    assert result.guess == "expense"
    assert "it shows a card payment" in result.reasons
    assert result.hints["totals"] == [{"label": "TOTAL", "amount": "$140.71"}]
    assert result.hints["taxes"] == [{"label": "GST 5%", "amount": "$6.40"}]


def test_a_supplier_bill() -> None:
    found = Extracted(
        "text",
        1,
        "AXLE WORLD INC\nINVOICE\nInvoice No: AW-5531\nBill To: Acme Trucks\nDue Date: Dec 28, "
        "2026\nNet 30\nAmount Due $917.56\nGST/HST 123456789 RT 0001",
    )
    result = classify("invoice_5531.pdf", found, vendors=["Axle World Inc", "", "Ax"])
    assert (result.guess, result.confidence) == ("bill", "high")
    assert "it names your supplier Axle World Inc" in result.reasons
    assert result.hints["numbers"] == [{"label": "invoice", "value": "AW-5531"}]
    assert result.hints["business_numbers"] == ["123456789 RT 0001"]
    assert result.hints["dates"] == ["Dec 28, 2026"]


def test_a_customer_order_becomes_an_invoice() -> None:
    found = Extracted("ocr", 1, "Purchase Order PO-778\nShip to: Ridgeway Haulage yard 2")
    result = classify("order from ridgeway.jpg", found, customers=["Ridgeway Haulage"])
    assert result.guess == "invoice"
    assert result.reasons[0] == "the file name says 'order'"


def test_a_stock_list_is_inventory() -> None:
    found = Extracted("sheet", 1, "", [["SKU", "Description", "Qty", "Unit cost"], ["BC", "x"]])
    result = classify("count_dec.xlsx", found)
    assert result.guess == "inventory" and result.confidence == "high"
    assert "its columns include sku, qty, unit cost" in result.reasons


def test_not_enough_to_go_on() -> None:
    result = classify("scan.pdf", Extracted("ocr", 1, "hello"))
    assert (result.guess, result.confidence, result.reasons) == ("unknown", "low", [])


def test_a_tie_is_unknown() -> None:
    result = classify("receipt stock.jpg", Extracted("ocr", 1, ""))
    assert result.guess == "unknown"


def test_a_narrow_lead_is_low_confidence() -> None:
    found = Extracted("ocr", 1, "Receipt\nAmount due $5.00\nDue date: Jan 5")
    result = classify("scan.jpg", found)
    assert (result.guess, result.confidence) == ("bill", "low")


def test_hints_are_capped_and_unique() -> None:
    text = "\n".join(["Date 2026-01-02"] * 3 + [f"Total ${i}.00" for i in range(9)])
    found = hints(text)
    assert found["dates"] == ["2026-01-02"]
    assert len(found["totals"]) == 5
    assert hints("Jan 5, 2026 and 5 March 2026 and 03/04/2026")["dates"] == [
        "Jan 5, 2026",
        "5 March 2026",
        "03/04/2026",
    ]
