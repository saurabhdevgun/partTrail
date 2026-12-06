"""Uploading and reviewing documents (receipts, bills, orders, stock lists).

The upload is the file itself as the request body (not a form), with its name in the
X-File-Name header (percent-encoded). It is checked by its bytes, saved sealed, answered at
once, and read in the background; the page polls GET /api/documents/{id} for the result.

Owners and managers see every upload; others see their own.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import quote, unquote
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import text

from app.auth import service
from app.auth.permissions import Permission, can
from app.core.keyring import TenantCipher
from app.db.session import tenant_transaction
from app.documents import store
from app.documents.sniff import MAX_BYTES, MIME, Unsupported, sniff

from .deps import Auth, CipherDep, EngineDep, SettingsDep, client_ip, require

router = APIRouter(prefix="/api/documents", tags=["documents"])
UploaderDep = Annotated[Auth, Depends(require(Permission.UPLOAD_DOCUMENTS))]


def clean_filename(raw: str | None) -> str:
    """The name as the person knows it: no folders, control characters or odd lengths."""
    name = unquote(raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in unicodedata.normalize("NFC", name) if ch.isprintable())
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:200] or "upload"


def _sees_everything(auth: Auth) -> bool:
    return can(auth.session.role, Permission.VIEW_EXPENSES)


class SummaryOut(BaseModel):
    id: UUID
    filename: str
    file_type: str
    size_bytes: int
    status: str
    guess: str | None
    uploaded_by_name: str | None
    created_at: datetime
    error: str | None


class UploadOut(BaseModel):
    id: UUID
    status: str
    duplicate: bool


class DetailOut(SummaryOut):
    method: str | None
    pages: int | None
    read_at: datetime | None
    text: str | None
    table: list[list[str]] | None
    table_rows: int | None
    notes: list[str]
    confidence: str | None
    reasons: list[str]
    hints: dict[str, Any]


def _summary_out(s: store.Summary) -> SummaryOut:
    return SummaryOut(
        id=s.id,
        filename=s.filename,
        file_type=s.file_type,
        size_bytes=s.size_bytes,
        status=s.status,
        guess=s.guess,
        uploaded_by_name=s.uploaded_by_name,
        created_at=s.created_at,
        error=s.error,
    )


def _visible(auth: Auth, summary: store.Summary) -> bool:
    return _sees_everything(auth) or summary.uploaded_by == auth.session.user_id


async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BYTES:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"Files can be up to {MAX_BYTES // (1024 * 1024)} MB.",
        )
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"Files can be up to {MAX_BYTES // (1024 * 1024)} MB.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def read_in_background(
    engine: Any, cipher: TenantCipher, tenant_id: UUID, doc_id: UUID, languages: str
) -> None:
    store.read(engine, cipher, tenant_id, doc_id, languages)


@router.post("", response_model=UploadOut, status_code=status.HTTP_201_CREATED)
async def upload(
    request: Request,
    background: BackgroundTasks,
    auth: UploaderDep,
    engine: EngineDep,
    cipher: CipherDep,
    settings: SettingsDep,
) -> UploadOut:
    data = await _body(request)
    try:
        file_type = sniff(data)
    except Unsupported as exc:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc)) from exc
    filename = clean_filename(request.headers.get("x-file-name"))
    tenant_id = auth.tenant.id
    with tenant_transaction(engine, tenant_id) as conn:
        saved = store.save(conn, cipher, tenant_id, auth.session.user_id, filename, data, file_type)
        if not saved.duplicate:
            service.audit(
                conn,
                tenant_id,
                "document_uploaded",
                actor=auth.session.user_id,
                entity="document",
                entity_id=str(saved.id),
                ip=client_ip(request),
                details={"file_type": file_type, "size_bytes": len(data)},
            )
        state = conn.execute(
            text("SELECT status FROM documents WHERE id = :i"), {"i": saved.id}
        ).scalar_one()
    if not saved.duplicate:
        background.add_task(
            read_in_background, engine, cipher, tenant_id, saved.id, settings.ocr_languages
        )
    return UploadOut(id=saved.id, status=state, duplicate=saved.duplicate)


@router.get("", response_model=list[SummaryOut])
def list_documents(auth: UploaderDep, engine: EngineDep, cipher: CipherDep) -> list[SummaryOut]:
    mine = None if _sees_everything(auth) else auth.session.user_id
    with tenant_transaction(engine, auth.tenant.id) as conn:
        found = store.listing(conn, cipher, auth.tenant.id, uploaded_by=mine)
    return [_summary_out(s) for s in found]


def _detail(auth: Auth, engine: Any, cipher: TenantCipher, doc_id: UUID) -> store.Detail:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        found = store.detail(conn, cipher, auth.tenant.id, doc_id)
    if found is None or not _visible(auth, found.summary):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found.")
    return found


@router.get("/{doc_id}", response_model=DetailOut)
def get_document(
    doc_id: UUID, auth: UploaderDep, engine: EngineDep, cipher: CipherDep
) -> DetailOut:
    found = _detail(auth, engine, cipher, doc_id)
    result = found.result or {}
    table = result.get("table")
    return DetailOut(
        **_summary_out(found.summary).model_dump(),
        method=found.method,
        pages=found.pages,
        read_at=found.read_at,
        text=result.get("text"),
        table=table[:100] if table else table,  # the page shows a preview
        table_rows=len(table) if table is not None else None,
        notes=result.get("notes", []),
        confidence=result.get("confidence"),
        reasons=result.get("reasons", []),
        hints=result.get("hints", {}),
    )


@router.get("/{doc_id}/file")
def download(doc_id: UUID, auth: UploaderDep, engine: EngineDep, cipher: CipherDep) -> Response:
    _detail(auth, engine, cipher, doc_id)  # exists and may be seen
    with tenant_transaction(engine, auth.tenant.id) as conn:
        found = store.original(conn, cipher, auth.tenant.id, doc_id)
    assert found is not None  # noqa: S101 - checked just above
    name, file_type, data = found
    return Response(
        data,
        media_type=MIME[file_type],
        headers={
            # Always a download, never shown in the page: an uploaded file can't run as ours.
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/{doc_id}/read", response_model=UploadOut)
def read_again(
    doc_id: UUID,
    background: BackgroundTasks,
    auth: UploaderDep,
    engine: EngineDep,
    cipher: CipherDep,
    settings: SettingsDep,
) -> UploadOut:
    """Try again after a failure, or read one whose reading never started."""
    found = _detail(auth, engine, cipher, doc_id)
    if found.summary.status not in ("received", "failed"):
        raise HTTPException(status.HTTP_409_CONFLICT, "It has been read already.")
    background.add_task(
        read_in_background, engine, cipher, auth.tenant.id, doc_id, settings.ocr_languages
    )
    return UploadOut(id=doc_id, status=found.summary.status, duplicate=False)


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    doc_id: UUID, request: Request, auth: UploaderDep, engine: EngineDep, cipher: CipherDep
) -> None:
    _detail(auth, engine, cipher, doc_id)
    with tenant_transaction(engine, auth.tenant.id) as conn:
        store.delete(conn, doc_id)
        service.audit(
            conn,
            auth.tenant.id,
            "document_deleted",
            actor=auth.session.user_id,
            entity="document",
            entity_id=str(doc_id),
            ip=client_ip(request),
        )
