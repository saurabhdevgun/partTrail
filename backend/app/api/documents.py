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
from decimal import Decimal
from typing import Annotated, Any, cast
from urllib.parse import quote, unquote
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.auth import service
from app.auth.permissions import Permission, can
from app.core.keyring import TenantCipher
from app.db.session import tenant_transaction
from app.documents import drafts, posting, reading, store, verify
from app.documents.sniff import MAX_BYTES, MIME, Unsupported, sniff
from app.quickbooks.client import QboApiError
from app.reports.money import today

from .ai import GatewayDep, explained_failures
from .deps import Auth, CipherDep, EngineDep, SettingsDep, client_ip, require
from .quickbooks import HttpDep, OAuthDep, open_client_or_explain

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
    file_type: str | None
    size_bytes: int | None
    status: str
    guess: str | None
    uploaded_by_name: str | None
    created_at: datetime
    error: str | None
    post_status: str | None
    source: str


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
        post_status=s.post_status,
        source=s.source,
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


# ---------------------------------------------------------------------------------------------
# Typed in by hand: an invoice, bill, expense or new part without uploading a file
# ---------------------------------------------------------------------------------------------


class NewEntryIn(BaseModel):
    kind: drafts.Kind
    customer_id: UUID | None = None  # an invoice started from a customer's page
    item_id: UUID | None = None  # an invoice started from a part's page


class NewEntryOut(BaseModel):
    id: UUID


def _pick(rows: list[Any], *words: str) -> UUID | None:
    """The account to start with: the only one there is, else the one named like QuickBooks'
    own default (e.g. "Inventory Asset"). The person can change it before posting."""
    if len(rows) == 1:
        return cast(UUID, rows[0].id)
    for word in words:  # the most telling name first
        for row in rows:
            if word in row.name.lower():
                return cast(UUID, row.id)
    return None


def starting_draft(conn: Any, body: NewEntryIn) -> drafts.AnyDraft:
    """A blank draft of this kind, with what can safely be filled in already."""
    on = today(conn)
    if body.kind == "inventory":
        accounts = conn.execute(
            text(
                "SELECT id, coalesce(fully_qualified_name, name) AS name, account_type AS type "
                "FROM accounts WHERE active AND qbo_id IS NOT NULL ORDER BY 2"
            )
        ).all()

        def of(kind: str) -> list[Any]:
            return [a for a in accounts if a.type == kind]

        return drafts.InventoryDraft(
            date=on,
            income_account_id=_pick(of("Income"), "sales of product", "sales"),
            expense_account_id=_pick(of("Cost of Goods Sold"), "cost of goods sold"),
            asset_account_id=_pick(of("Other Current Asset"), "inventory"),
            parts=[drafts.NewPart()],
        )
    if body.kind == "invoice":
        customer = drafts.Party()
        if body.customer_id is not None:
            name = conn.execute(
                text("SELECT display_name FROM customers WHERE id = :i"), {"i": body.customer_id}
            ).scalar_one_or_none()
            if name is not None:
                customer = drafts.Party(id=body.customer_id, name=name[:100])
        line = drafts.ItemLine()
        if body.item_id is not None:
            part = conn.execute(
                text("SELECT id, part_number, name, unit_price FROM items WHERE id = :i"),
                {"i": body.item_id},
            ).one_or_none()
            if part is not None:
                line = drafts.ItemLine(
                    item_id=part.id,
                    part_number=(part.part_number or "")[:100],
                    description=(part.name or "")[:1000],
                    unit_price=part.unit_price or Decimal("0"),
                )
        return drafts.InvoiceDraft(date=on, customer=customer, item_lines=[line])
    if body.kind == "bill":
        return drafts.BillDraft(date=on, lines=[drafts.AccountLine()])
    return drafts.ExpenseDraft(date=on, tax_inclusive=True, lines=[drafts.AccountLine()])


@router.post("/new", response_model=NewEntryOut, status_code=status.HTTP_201_CREATED)
def new_entry(
    body: NewEntryIn, request: Request, auth: UploaderDep, engine: EngineDep, cipher: CipherDep
) -> NewEntryOut:
    """Start an invoice, bill, expense or new parts by hand. Like an upload's draft, it is
    checked and confirmed before anything goes to QuickBooks."""
    tenant_id = auth.tenant.id
    with tenant_transaction(engine, tenant_id) as conn:
        doc_id = store.create_typed(conn, cipher, tenant_id, auth.session.user_id, body.kind)
        posting.save_draft(conn, cipher, tenant_id, doc_id, starting_draft(conn, body))
        service.audit(
            conn,
            tenant_id,
            "document_typed",
            actor=auth.session.user_id,
            entity="document",
            entity_id=str(doc_id),
            ip=client_ip(request),
            details={"kind": body.kind},
        )
    return NewEntryOut(id=doc_id)


# ---------------------------------------------------------------------------------------------
# Drafts and posting to QuickBooks (Day 16)
# ---------------------------------------------------------------------------------------------


class RefOut(BaseModel):
    id: UUID
    name: str


class AccountOut(RefOut):
    type: str | None


class ReferenceOut(BaseModel):
    expense_accounts: list[AccountOut]
    payment_accounts: list[AccountOut]
    income_accounts: list[AccountOut]
    cogs_accounts: list[AccountOut]
    asset_accounts: list[AccountOut]
    tax_codes: list[RefOut]
    vendors: list[RefOut]


@router.get("/reference", response_model=ReferenceOut)
def reference(auth: UploaderDep, engine: EngineDep) -> ReferenceOut:
    """What a draft can point at: for the pick lists on the review page."""
    with tenant_transaction(engine, auth.tenant.id) as conn:
        accounts = conn.execute(
            text(
                "SELECT id, coalesce(fully_qualified_name, name) AS name, account_type AS type "
                "FROM accounts WHERE active AND qbo_id IS NOT NULL ORDER BY 2"
            )
        ).all()
        taxes = conn.execute(
            text("SELECT id, name FROM tax_codes WHERE active AND qbo_id IS NOT NULL ORDER BY name")
        ).all()
        vendors = conn.execute(
            text(
                "SELECT id, display_name AS name FROM vendors WHERE active "
                "ORDER BY display_name LIMIT 2000"
            )
        ).all()

    def of(*types: str) -> list[AccountOut]:
        return [AccountOut(id=a.id, name=a.name, type=a.type) for a in accounts if a.type in types]

    return ReferenceOut(
        expense_accounts=of(*sorted(drafts.EXPENSE_TYPES)),
        payment_accounts=of("Bank", "Credit Card"),
        income_accounts=of("Income", "Other Income"),
        cogs_accounts=of("Cost of Goods Sold"),
        asset_accounts=of("Other Current Asset"),
        tax_codes=[RefOut(id=t.id, name=t.name) for t in taxes],
        vendors=[RefOut(id=v.id, name=v.name) for v in vendors],
    )


class MakeDraftIn(BaseModel):
    kind: drafts.Kind | None = None  # default: the first guess


class DraftOut(BaseModel):
    draft: dict[str, Any] | None
    problems: list[str]
    warnings: list[str]
    post_status: str | None
    qbo_type: str | None
    qbo_ids: list[str] | None
    posted_at: datetime | None
    post_error: str | None
    # Read back from QuickBooks, found as sent, and kept in PartTrail (None: not yet / older).
    verified_at: datetime | None = None
    verify_note: str | None = None


def _draft_out(conn: Any, cipher: TenantCipher, tenant_id: UUID, doc_id: UUID) -> DraftOut:
    draft = posting.load_draft(conn, cipher, tenant_id, doc_id)
    known = posting.load_known(conn)
    found = posting.state(conn, doc_id)
    return DraftOut(
        draft=drafts.dump(draft) if draft else None,
        problems=drafts.check(draft, known) if draft else [],
        warnings=drafts.warnings(draft, known) if draft else [],
        post_status=found["post_status"],
        qbo_type=found["qbo_type"],
        qbo_ids=found["qbo_ids"],
        posted_at=found["posted_at"],
        post_error=found["post_error"],
        verified_at=found["verified_at"],
        verify_note=found["verify_note"],
    )


def _not_posted(found: store.Detail, engine: Any, tenant_id: UUID) -> None:
    with tenant_transaction(engine, tenant_id) as conn:
        status_now = posting.state(conn, found.summary.id)["post_status"]
    if status_now in ("posted", "posting"):
        raise HTTPException(status.HTTP_409_CONFLICT, "It has been sent to QuickBooks already.")


@router.post("/{doc_id}/draft", response_model=DraftOut)
def make_draft(
    doc_id: UUID,
    body: MakeDraftIn,
    request: Request,
    auth: UploaderDep,
    engine: EngineDep,
    cipher: CipherDep,
    gateway: GatewayDep,
) -> DraftOut:
    """The AI reads the document into a draft (one AI call). Replaces any earlier draft."""
    found = _detail(auth, engine, cipher, doc_id)
    if found.summary.source == "typed":
        raise HTTPException(status.HTTP_409_CONFLICT, "There's no file to read: fill it in here.")
    if found.summary.status != "read" or found.result is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "The document hasn't been read yet.")
    _not_posted(found, engine, auth.tenant.id)
    kind = body.kind or found.summary.guess or ""
    if kind not in drafts.KINDS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Choose what this is: an expense, a bill, an invoice or new parts.",
        )
    with explained_failures():
        try:
            draft = reading.read_with_ai(
                engine, gateway, auth.tenant.id, auth.session.user_id, kind, found.result
            )
        except reading.BadReading as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    with tenant_transaction(engine, auth.tenant.id) as conn:
        posting.save_draft(conn, cipher, auth.tenant.id, doc_id, draft)
        service.audit(
            conn,
            auth.tenant.id,
            "document_drafted",
            actor=auth.session.user_id,
            entity="document",
            entity_id=str(doc_id),
            ip=client_ip(request),
            details={"kind": kind},
        )
        return _draft_out(conn, cipher, auth.tenant.id, doc_id)


@router.get("/{doc_id}/draft", response_model=DraftOut)
def get_draft(doc_id: UUID, auth: UploaderDep, engine: EngineDep, cipher: CipherDep) -> DraftOut:
    _detail(auth, engine, cipher, doc_id)
    with tenant_transaction(engine, auth.tenant.id) as conn:
        return _draft_out(conn, cipher, auth.tenant.id, doc_id)


@router.put("/{doc_id}/draft", response_model=DraftOut)
def edit_draft(
    doc_id: UUID,
    body: drafts.Draft,
    auth: UploaderDep,
    engine: EngineDep,
    cipher: CipherDep,
) -> DraftOut:
    """Save a person's corrections. Checked again (and against QuickBooks) when posted."""
    found = _detail(auth, engine, cipher, doc_id)
    _not_posted(found, engine, auth.tenant.id)
    with tenant_transaction(engine, auth.tenant.id) as conn:
        posting.save_draft(conn, cipher, auth.tenant.id, doc_id, body)
        return _draft_out(conn, cipher, auth.tenant.id, doc_id)


PosterDep = Annotated[Auth, Depends(require(Permission.POST_TO_QUICKBOOKS))]


class PostIn(BaseModel):
    confirm: bool


@router.post("/{doc_id}/post", response_model=DraftOut)
def post_to_quickbooks(
    doc_id: UUID,
    body: PostIn,
    request: Request,
    auth: PosterDep,
    engine: EngineDep,
    cipher: CipherDep,
    oauth: OAuthDep,
    http: HttpDep,
) -> Any:
    """Write the confirmed draft to QuickBooks, once."""
    if not body.confirm:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Confirm to send it.")
    _detail(auth, engine, cipher, doc_id)
    tenant_id = auth.tenant.id
    client = open_client_or_explain(engine, cipher, oauth, http, tenant_id)
    try:
        posted = posting.post(engine, cipher, client, tenant_id, auth.session.user_id, doc_id)
    except posting.CannotPost as exc:
        return JSONResponse(
            {"detail": "This draft isn't ready yet.", "problems": exc.problems},
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    except posting.AlreadyPosted as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "It has been sent already.") from exc
    except posting.PostingBusy as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "It's being sent right now.") from exc
    except QboApiError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"QuickBooks said: {exc.message}") from exc
    with tenant_transaction(engine, tenant_id) as conn:
        service.audit(
            conn,
            tenant_id,
            "document_posted",
            actor=auth.session.user_id,
            entity="document",
            entity_id=str(doc_id),
            ip=client_ip(request),
            details={"qbo_type": posted.qbo_type, "qbo_ids": posted.qbo_ids},
        )
        return _draft_out(conn, cipher, tenant_id, doc_id)


@router.post("/{doc_id}/check", response_model=DraftOut)
def check_again(
    doc_id: UUID,
    auth: UploaderDep,
    engine: EngineDep,
    cipher: CipherDep,
    oauth: OAuthDep,
    http: HttpDep,
) -> DraftOut:
    """Read a posted record back from QuickBooks again, when the first check couldn't finish."""
    _detail(auth, engine, cipher, doc_id)
    tenant_id = auth.tenant.id
    client = open_client_or_explain(engine, cipher, oauth, http, tenant_id)
    if verify.recheck(engine, client, tenant_id, doc_id) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "There's nothing to check for this one.")
    with tenant_transaction(engine, tenant_id) as conn:
        return _draft_out(conn, cipher, tenant_id, doc_id)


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
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This was typed in: there's no file.")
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
