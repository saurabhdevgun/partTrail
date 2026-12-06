"""Work out what an uploaded file really is from its first bytes.

The name and the browser's content type are ignored: a renamed file is judged by what it is.
Anything not on the list is refused, including spreadsheets with macros (.xlsm), old .xls files
and archives that merely look like spreadsheets.
"""

from __future__ import annotations

import io
import zipfile
from typing import Literal

FileType = Literal["jpeg", "png", "webp", "tiff", "pdf", "xlsx", "csv"]
IMAGE_TYPES: frozenset[str] = frozenset({"jpeg", "png", "webp", "tiff"})
MAX_BYTES = 15 * 1024 * 1024

MIME: dict[str, str] = {
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "tiff": "image/tiff",
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
}


class Unsupported(ValueError):
    """The file can't be used; the message is safe to show."""


def sniff(data: bytes) -> FileType:
    if not data:
        raise Unsupported("The file is empty.")
    if len(data) > MAX_BYTES:
        raise Unsupported(f"Files can be up to {MAX_BYTES // (1024 * 1024)} MB.")
    head = data[:16]
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if data[:1024].lstrip().startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return _office(data)
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        raise Unsupported("Old Excel files (.xls) aren't supported. Save it as .xlsx or CSV.")
    if _looks_like_text(data):
        return "csv"
    raise Unsupported("Upload a photo (JPEG, PNG, WebP), a PDF, an Excel file or a CSV.")


def _office(data: bytes) -> FileType:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
    except zipfile.BadZipFile as exc:
        raise Unsupported("The file is damaged.") from exc
    if "xl/workbook.xml" not in names or "[Content_Types].xml" not in names:
        raise Unsupported("Only Excel workbooks (.xlsx) are accepted, not other zip files.")
    if "xl/vbaProject.bin" in names:
        raise Unsupported("Workbooks with macros aren't accepted. Save it as a plain .xlsx.")
    return "xlsx"


def _looks_like_text(data: bytes) -> bool:
    sample = data[:65536]
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exc.start < len(sample) - 4:  # not just a character cut off at the sample's end
            try:
                sample.decode("cp1252")
            except UnicodeDecodeError:
                return False
    printable = sum(1 for b in sample if b >= 32 or b in (9, 10, 13))
    return printable / len(sample) > 0.97
