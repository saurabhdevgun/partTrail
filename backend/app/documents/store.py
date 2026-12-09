"""Uploaded documents in the company's own database, sealed with the company key.

Reading a document (OCR can take several seconds a page) happens after the upload has been
answered: the upload is saved as "received", then read() moves it to "reading" and on to "read"
or "failed". Only one reader works on a document at a time.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from app.core.keyring import TenantCipher
from app.core.logs import get_logger
from app.db.keystore import DbKeyStore
from app.db.session import tenant_transaction
from app.documents import classify, extract
from app.documents.sniff import FileType, Unsupported
from app.security import document_content_context as content_context
from app.security import document_extracted_context as extracted_context
from app.security import document_filename_context as filename_context

log = get_logger("parttrail.documents")


@dataclass(frozen=True)
class Saved:
    id: UUID
    duplicate: bool


@dataclass(frozen=True)
class Summary:
    id: UUID
    filename: str
    file_type: str | None  # None for an entry typed in by hand (no file)
    size_bytes: int | None
    status: str
    guess: str | None
    uploaded_by: UUID
    uploaded_by_name: str | None
    created_at: datetime
    error: str | None
    post_status: str | None = None  # posting / posted / failed, once a draft was sent
    source: str = "upload"  # upload, or typed (made by hand, no file)


@dataclass(frozen=True)
class Detail:
    summary: Summary
    method: str | None
    pages: int | None
    read_at: datetime | None
    result: dict[str, Any] | None  # text, table, notes, guess, confidence, reasons, hints


def save(
    conn: Connection,
    cipher: TenantCipher,
    tenant_id: UUID,
    user_id: UUID,
    filename: str,
    data: bytes,
    file_type: FileType,
) -> Saved:
    digest = hashlib.sha256(data).digest()
    existing = conn.execute(
        text("SELECT id FROM documents WHERE sha256 = :h"), {"h": digest}
    ).scalar_one_or_none()
    if existing is not None:
        return Saved(existing, duplicate=True)
    doc_id = conn.execute(text("SELECT gen_random_uuid()")).scalar_one()
    store = DbKeyStore(conn)
    key = str(doc_id)
    conn.execute(
        text(
            "INSERT INTO documents (id, tenant_id, uploaded_by, file_type, size_bytes, sha256, "
            "filename_enc, content_enc) VALUES (:i, :t, :u, :ft, :n, :h, :fn, :c)"
        ),
        {
            "i": doc_id,
            "t": tenant_id,
            "u": user_id,
            "ft": file_type,
            "n": len(data),
            "h": digest,
            "fn": cipher.seal(
                store, tenant_id, filename.encode(), filename_context(tenant_id, key)
            ),
            "c": cipher.seal(store, tenant_id, data, content_context(tenant_id, key)),
        },
    )
    return Saved(doc_id, duplicate=False)


TITLES = {"expense": "Expense", "bill": "Bill", "invoice": "Invoice", "inventory": "New parts"}


def create_typed(
    conn: Connection, cipher: TenantCipher, tenant_id: UUID, user_id: UUID, kind: str
) -> UUID:
    """An entry made by hand: no file to read, so it is ready for its draft at once."""
    doc_id: UUID = conn.execute(text("SELECT gen_random_uuid()")).scalar_one()
    conn.execute(
        text(
            "INSERT INTO documents (id, tenant_id, uploaded_by, source, status, guess, "
            "filename_enc, read_at) VALUES (:i, :t, :u, 'typed', 'read', :g, :fn, now())"
        ),
        {
            "i": doc_id,
            "t": tenant_id,
            "u": user_id,
            "g": kind,
            "fn": cipher.seal(
                DbKeyStore(conn),
                tenant_id,
                TITLES[kind].encode(),
                filename_context(tenant_id, str(doc_id)),
            ),
        },
    )
    return doc_id


_SUMMARY = (
    "d.id, d.filename_enc, d.file_type, d.size_bytes, d.status, d.guess, d.uploaded_by, "
    "u.full_name, d.created_at, d.error, d.post_status, d.source"
)


def _summary(conn: Connection, cipher: TenantCipher, tenant_id: UUID, row: Any) -> Summary:
    name = cipher.open(
        DbKeyStore(conn),
        tenant_id,
        bytes(row.filename_enc),
        filename_context(tenant_id, str(row.id)),
    ).decode()
    return Summary(
        row.id,
        name,
        row.file_type,
        row.size_bytes,
        row.status,
        row.guess,
        row.uploaded_by,
        row.full_name,
        row.created_at,
        row.error,
        row.post_status,
        row.source,
    )


def listing(
    conn: Connection,
    cipher: TenantCipher,
    tenant_id: UUID,
    uploaded_by: UUID | None = None,
    limit: int = 50,
) -> list[Summary]:
    rows = conn.execute(
        text(
            f"SELECT {_SUMMARY} FROM documents d "  # noqa: S608 - fixed column list
            "LEFT JOIN users u ON u.tenant_id = d.tenant_id AND u.id = d.uploaded_by "
            "WHERE (CAST(:u AS uuid) IS NULL OR d.uploaded_by = :u) "
            "ORDER BY d.created_at DESC, d.id LIMIT :n"
        ),
        {"u": uploaded_by, "n": limit},
    ).all()
    return [_summary(conn, cipher, tenant_id, row) for row in rows]


def detail(conn: Connection, cipher: TenantCipher, tenant_id: UUID, doc_id: UUID) -> Detail | None:
    row = conn.execute(
        text(
            f"SELECT {_SUMMARY}, d.method, d.pages, d.read_at, d.extracted_enc "  # noqa: S608
            "FROM documents d "
            "LEFT JOIN users u ON u.tenant_id = d.tenant_id AND u.id = d.uploaded_by "
            "WHERE d.id = :i"
        ),
        {"i": doc_id},
    ).one_or_none()
    if row is None:
        return None
    result = None
    if row.extracted_enc is not None:
        raw = cipher.open(
            DbKeyStore(conn),
            tenant_id,
            bytes(row.extracted_enc),
            extracted_context(tenant_id, str(row.id)),
        )
        result = json.loads(raw)
    return Detail(
        _summary(conn, cipher, tenant_id, row), row.method, row.pages, row.read_at, result
    )


def original(
    conn: Connection, cipher: TenantCipher, tenant_id: UUID, doc_id: UUID
) -> tuple[str, str, bytes] | None:
    """(filename, file type, bytes) of the uploaded file; None if there is none."""
    row = conn.execute(
        text("SELECT id, filename_enc, file_type, content_enc FROM documents WHERE id = :i"),
        {"i": doc_id},
    ).one_or_none()
    if row is None or row.content_enc is None:
        return None
    store, key = DbKeyStore(conn), str(row.id)
    name = cipher.open(store, tenant_id, bytes(row.filename_enc), filename_context(tenant_id, key))
    data = cipher.open(store, tenant_id, bytes(row.content_enc), content_context(tenant_id, key))
    return name.decode(), row.file_type, data


def delete(conn: Connection, doc_id: UUID) -> bool:
    return bool(conn.execute(text("DELETE FROM documents WHERE id = :i"), {"i": doc_id}).rowcount)


def read(
    engine: Engine, cipher: TenantCipher, tenant_id: UUID, doc_id: UUID, languages: str
) -> str:
    """Read a received (or failed) document and save what was found. Never raises.
    Returns the new status, or "" if it wasn't waiting to be read."""
    with tenant_transaction(engine, tenant_id) as conn:
        claimed = conn.execute(
            text(
                "UPDATE documents SET status = 'reading', error = NULL WHERE id = :i "
                "AND status IN ('received', 'failed') RETURNING id"
            ),
            {"i": doc_id},
        ).scalar_one_or_none()
        if claimed is None:
            return ""
        found = original(conn, cipher, tenant_id, doc_id)
        assert found is not None  # noqa: S101 - just claimed in this transaction
        names = conn.execute(
            text(
                "SELECT 'vendor' AS kind, display_name AS name FROM vendors "
                "UNION ALL SELECT 'customer', display_name FROM customers"
            )
        ).all()
    filename, file_type, data = found
    try:
        extracted = extract.extract(data, cast(FileType, file_type), languages)
        guessed = classify.classify(
            filename,
            extracted,
            vendors=[r.name for r in names if r.kind == "vendor"],
            customers=[r.name for r in names if r.kind == "customer"],
        )
    except Unsupported as exc:
        return _failed(engine, tenant_id, doc_id, str(exc))
    except extract.OcrUnavailable:
        log.error("documents.ocr_unavailable")
        return _failed(engine, tenant_id, doc_id, "Reading photos isn't set up on this server yet.")
    except Exception as exc:
        log.warning("documents.read_failed", extra={"error": type(exc).__name__})
        return _failed(engine, tenant_id, doc_id, "Something went wrong reading this file.")
    result = {**extracted.to_dict(), **guessed.to_dict()}
    with tenant_transaction(engine, tenant_id) as conn:
        conn.execute(
            text(
                "UPDATE documents SET status = 'read', extracted_enc = :e, guess = :g, "
                "method = :m, pages = :p, read_at = now() WHERE id = :i"
            ),
            {
                "i": doc_id,
                "e": cipher.seal(
                    DbKeyStore(conn),
                    tenant_id,
                    json.dumps(result).encode(),
                    extracted_context(tenant_id, str(doc_id)),
                ),
                "g": guessed.guess,
                "m": extracted.method,
                "p": extracted.pages,
            },
        )
    return "read"


def _failed(engine: Engine, tenant_id: UUID, doc_id: UUID, message: str) -> str:
    with tenant_transaction(engine, tenant_id) as conn:
        conn.execute(
            text("UPDATE documents SET status = 'failed', error = :e WHERE id = :i"),
            {"i": doc_id, "e": message[:200]},
        )
    return "failed"
