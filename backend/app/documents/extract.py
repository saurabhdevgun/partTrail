"""Read what's in a document, without AI.

* Photos: cleaned up (turned upright, grey, small ones enlarged) and read with Tesseract OCR,
  English and French.
* PDFs: each page's own text when it has some; pages that are only a picture (scans) are drawn
  at 200 dpi and read with OCR.
* Excel and CSV: the rows of the first sheet, as text cells.

Limits protect the server from huge or booby-trapped files: pages, pixels, rows, columns, the
unpacked size of a workbook, and the time OCR may take on a page.
"""

from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import warnings
import zipfile
from dataclasses import dataclass, field
from typing import Any, Literal

from app.documents.sniff import IMAGE_TYPES, FileType, Unsupported

Method = Literal["text", "ocr", "sheet", "csv"]

MAX_PAGES = 20
MAX_OCR_PAGES = 10
MAX_PIXELS = 40_000_000
RENDER_DPI = 200
MAX_RENDER_SIDE = 4000
MAX_ROWS = 5000
MAX_COLUMNS = 60
MAX_CELL = 500
MAX_TEXT = 100_000
MAX_UNZIPPED = 60 * 1024 * 1024
MAX_ZIP_RATIO = 100
OCR_SECONDS = 60
MIN_PAGE_TEXT = 25  # fewer characters than this: treat the page as a picture
LANGUAGES_RE = re.compile(r"^[a-z_]{3,10}(\+[a-z_]{3,10}){0,4}$")


class OcrUnavailable(RuntimeError):
    pass


@dataclass
class Extracted:
    method: Method
    pages: int = 0
    text: str = ""
    table: list[list[str]] | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "pages": self.pages,
            "text": self.text,
            "table": self.table,
            "notes": self.notes,
        }


def extract(data: bytes, file_type: FileType, languages: str = "eng+fra") -> Extracted:
    if file_type in IMAGE_TYPES:
        return Extracted("ocr", pages=1, text=ocr_image(data, languages))
    if file_type == "pdf":
        return _pdf(data, languages)
    if file_type == "xlsx":
        return _xlsx(data)
    return _csv(data)


# ---------------------------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------------------------


def _open_image(data: bytes) -> Any:
    from PIL import Image, ImageOps

    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            image = Image.open(io.BytesIO(data))  # reads the size, not yet the pixels
            if image.width * image.height > MAX_PIXELS:
                raise Image.DecompressionBombError("too many pixels")
            image.load()
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise Unsupported("The picture is too large. Send a smaller photo.") from exc
        except (OSError, ValueError, SyntaxError) as exc:
            raise Unsupported("The picture can't be opened. It may be damaged.") from exc
    if getattr(image, "n_frames", 1) > 1:
        image.seek(0)  # multi-page TIFF: the first page
    return ImageOps.exif_transpose(image)


def _prepare(image: Any) -> bytes:
    from PIL import ImageOps

    grey = ImageOps.autocontrast(image.convert("L"))
    if grey.width < 1200:  # phone screenshots and small scans read better enlarged
        factor = 1200 / grey.width
        grey = grey.resize((1200, max(1, int(grey.height * factor))))
    out = io.BytesIO()
    grey.save(out, format="PNG")
    return out.getvalue()


def tesseract(png: bytes, languages: str) -> str:
    if not LANGUAGES_RE.match(languages):
        raise ValueError(f"bad OCR languages: {languages!r}")
    binary = shutil.which("tesseract")
    if binary is None:
        raise OcrUnavailable("tesseract is not installed")
    try:
        done = subprocess.run(  # noqa: S603 - fixed program and arguments, image on stdin
            [binary, "stdin", "stdout", "-l", languages, "--psm", "3"],
            input=png,
            capture_output=True,
            timeout=OCR_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise Unsupported("Reading this page took too long. Try a clearer photo.") from exc
    if done.returncode != 0:
        raise OcrUnavailable(done.stderr.decode(errors="replace")[:200])
    return _tidy(done.stdout.decode("utf-8", errors="replace"))


def ocr_image(data: bytes, languages: str) -> str:
    return tesseract(_prepare(_open_image(data)), languages)


def _tidy(text: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    tidy = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return tidy[:MAX_TEXT]


# ---------------------------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------------------------


def _pdf(data: bytes, languages: str) -> Extracted:
    import pypdfium2 as pdfium

    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if "password" in str(exc).lower():
            raise Unsupported("The PDF has a password. Send one without it.") from exc
        raise Unsupported("The PDF can't be opened. It may be damaged.") from exc
    try:
        count = len(document)
        if count == 0:
            raise Unsupported("The PDF has no pages.")
        result = Extracted("text", pages=count)
        if count > MAX_PAGES:
            result.notes.append(f"Only the first {MAX_PAGES} of {count} pages were read.")
        texts: list[str] = []
        scanned = 0
        for index in range(min(count, MAX_PAGES)):
            page = document[index]
            page_text = page.get_textpage().get_text_range()
            if len(page_text.strip()) < MIN_PAGE_TEXT:
                if scanned >= MAX_OCR_PAGES:
                    result.notes.append(f"Only the first {MAX_OCR_PAGES} scanned pages were read.")
                    break
                width, height = page.get_size()
                scale = min(RENDER_DPI / 72, MAX_RENDER_SIDE / max(width, height, 1))
                image = page.render(scale=scale, grayscale=True).to_pil()
                page_text = tesseract(_prepare(image), languages)
                scanned += 1
                result.method = "ocr"
            texts.append(_tidy(page_text))
        result.text = "\n\n".join(t for t in texts if t)[:MAX_TEXT]
        return result
    finally:
        document.close()


# ---------------------------------------------------------------------------------------------
# Spreadsheets
# ---------------------------------------------------------------------------------------------


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()[:MAX_CELL]


def _table(rows: Any, notes: list[str]) -> list[list[str]]:
    table: list[list[str]] = []
    wide = False
    for row in rows:
        if len(table) >= MAX_ROWS:
            notes.append(f"Only the first {MAX_ROWS} rows were read.")
            break
        cells = [_cell(v) for v in row]
        if len(cells) > MAX_COLUMNS:
            cells, wide = cells[:MAX_COLUMNS], True
        while cells and not cells[-1]:
            cells.pop()
        if cells:
            table.append(cells)
    if wide:
        notes.append(f"Only the first {MAX_COLUMNS} columns were read.")
    return table


def _xlsx(data: bytes) -> Extracted:
    from openpyxl import load_workbook

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        unpacked = sum(info.file_size for info in archive.infolist())
    if unpacked > MAX_UNZIPPED or unpacked > MAX_ZIP_RATIO * len(data):
        raise Unsupported("The workbook is too large once opened.")
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many kinds for broken files
        raise Unsupported("The workbook can't be opened. It may be damaged.") from exc
    try:
        result = Extracted("sheet", pages=len(book.sheetnames))
        if len(book.sheetnames) > 1:
            result.notes.append(
                f"Only the first sheet was read ({len(book.sheetnames)} sheets in the file)."
            )
        sheet = book.worksheets[0]
        result.table = _table(sheet.iter_rows(values_only=True), result.notes)
        return result
    finally:
        book.close()


def _csv(data: bytes) -> Extracted:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")  # sniff() only accepts text that decodes one way or another
    sample = text[:20000]
    try:
        dialect: Any = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    result = Extracted("csv", pages=1)
    result.table = _table(csv.reader(io.StringIO(text), dialect), result.notes)
    return result
