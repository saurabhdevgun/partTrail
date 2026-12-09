"""Write a confirmed draft to QuickBooks, once.

1. Claim the document for posting and give it a request id (kept for every retry).
2. Check the draft again against the company's records (check() must find nothing).
3. Create a new supplier or customer first if the draft asks for one.
4. Create the Purchase, Bill, Invoice or Items, each with a request id derived from the
   document's: QuickBooks returns the record it already made for a repeated id, so a retry
   after a timeout or a crash never makes a second one.
5. Read what was made back from QuickBooks and check it is what was sent (verify.py); then
   keep QuickBooks' stored copy in our tables straight away, so PartTrail shows what
   QuickBooks holds without waiting for the change sync. A check that can't finish now is
   finished by the next sync, or by "Check again".
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from app.core.keyring import TenantCipher
from app.core.logs import get_logger
from app.db.keystore import DbKeyStore
from app.db.session import tenant_transaction
from app.documents import drafts, verify
from app.documents.drafts import BillDraft, ExpenseDraft, InventoryDraft, InvoiceDraft, Known
from app.quickbooks import importer
from app.quickbooks.client import QboApiError, QboClient
from app.security import document_draft_context

log = get_logger("parttrail.documents")
AnyDraft = ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft


class CannotPost(Exception):
    """Not ready: the problems are listed for the person."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class AlreadyPosted(Exception):
    pass


class PostingBusy(Exception):
    pass


@dataclass(frozen=True)
class Posted:
    qbo_type: str
    qbo_ids: list[str]
    check: verify.Check  # read back from QuickBooks, compared, kept in our tables


def load_known(conn: Connection) -> Known:
    def ids(table: str) -> dict[UUID, str | None]:
        rows = conn.execute(text(f"SELECT id, qbo_id FROM {table} WHERE active")).all()  # noqa: S608
        return {r.id: r.qbo_id for r in rows}

    accounts = conn.execute(
        text("SELECT id, qbo_id, account_type FROM accounts WHERE active")
    ).all()
    return Known(
        vendors=ids("vendors"),
        customers=ids("customers"),
        items=ids("items"),
        accounts={r.id: r.qbo_id for r in accounts},
        account_types={r.id: r.account_type for r in accounts if r.account_type},
        tax_codes=ids("tax_codes"),
        stock={
            r.id: r.qty_on_hand
            for r in conn.execute(
                text(
                    "SELECT id, qty_on_hand FROM items "
                    "WHERE active AND type = 'inventory' AND qty_on_hand IS NOT NULL"
                )
            )
        },
    )


def save_draft(
    conn: Connection, cipher: TenantCipher, tenant_id: UUID, doc_id: UUID, draft: AnyDraft
) -> None:
    sealed = cipher.seal(
        DbKeyStore(conn),
        tenant_id,
        json.dumps(drafts.dump(draft)).encode(),
        document_draft_context(tenant_id, str(doc_id)),
    )
    conn.execute(
        text("UPDATE documents SET draft_kind = :k, draft_enc = :d WHERE id = :i"),
        {"i": doc_id, "k": draft.kind, "d": sealed},
    )


def load_draft(
    conn: Connection, cipher: TenantCipher, tenant_id: UUID, doc_id: UUID
) -> AnyDraft | None:
    sealed = conn.execute(
        text("SELECT draft_enc FROM documents WHERE id = :i"), {"i": doc_id}
    ).scalar_one_or_none()
    if sealed is None:
        return None
    raw = cipher.open(
        DbKeyStore(conn), tenant_id, bytes(sealed), document_draft_context(tenant_id, str(doc_id))
    )
    return drafts.parse(json.loads(raw))


def _sub_id(request_id: UUID, part: str) -> str:
    return str(uuid.uuid5(request_id, part))


def post(
    engine: Engine,
    cipher: TenantCipher,
    client: QboClient,
    tenant_id: UUID,
    user_id: UUID,
    doc_id: UUID,
) -> Posted:
    # 1-2. Claim, and check against today's records.
    with tenant_transaction(engine, tenant_id) as conn:
        row = conn.execute(
            text(
                "SELECT post_status, request_id, "
                "posted_at > now() - interval '10 minutes' AS recent "
                "FROM documents WHERE id = :i FOR UPDATE"
            ),
            {"i": doc_id},
        ).one()
        if row.post_status == "posted":
            raise AlreadyPosted
        if row.post_status == "posting" and row.recent:
            # Started under 10 minutes ago. Older: it was cut off, and trying again with the
            # same request id is safe.
            raise PostingBusy
        draft = load_draft(conn, cipher, tenant_id, doc_id)
        if draft is None:
            raise CannotPost(["Make a draft first."])
        known = load_known(conn)
        problems = drafts.check(draft, known)
        if problems:
            raise CannotPost(problems)
        request_id = row.request_id or uuid.uuid4()
        conn.execute(
            text(
                "UPDATE documents SET post_status = 'posting', request_id = :r, post_error = NULL, "
                "posted_at = now() WHERE id = :i"
            ),
            {"i": doc_id, "r": request_id},
        )
    try:
        posted = _write(engine, client, tenant_id, draft, known, request_id)
    except QboApiError as exc:
        _finish(engine, tenant_id, doc_id, "failed", error=exc.message)
        log.warning("documents.post_failed", extra={"status": exc.status, "code": exc.code})
        raise
    except Exception:
        _finish(engine, tenant_id, doc_id, "failed", error="Something went wrong. Try again.")
        raise
    _finish(engine, tenant_id, doc_id, "posted", posted=posted, user_id=user_id)
    verify.save(engine, tenant_id, doc_id, posted.check)
    return posted


def _write(
    engine: Engine,
    client: QboClient,
    tenant_id: UUID,
    draft: AnyDraft,
    known: Known,
    request_id: UUID,
) -> Posted:
    if isinstance(draft, InventoryDraft):
        created, sent = [], []
        for n, part in enumerate(draft.parts):
            if part.existing_item_id is not None:
                continue
            body = drafts.part_payload(draft, part, known)
            created.append(client.create("Item", body, _sub_id(request_id, f"item:{n}")))
            sent.append(body)
        ids = [str(i["Id"]) for i in created]
        expected = verify.digest("Item", sent)
        check = verify.confirm(engine, client, tenant_id, "Item", ids, expected, created)
        return Posted("Item", ids, check)

    party = draft.customer if isinstance(draft, InvoiceDraft) else draft.vendor
    party_kind = "Customer" if isinstance(draft, InvoiceDraft) else "Vendor"
    party_qbo_id: str | None = None
    if party.id is not None:
        lookup = known.customers if party_kind == "Customer" else known.vendors
        party_qbo_id = lookup[party.id]
    elif party.create:
        made = client.create(
            party_kind, {"DisplayName": party.name.strip()}, _sub_id(request_id, "party")
        )
        importer.apply_changes(engine, tenant_id, {party_kind: [made]})
        party_qbo_id = str(made["Id"])
    entity, body = drafts.payload(draft, known, party_qbo_id)
    record = client.create(entity, body, str(request_id))
    ids = [str(record["Id"])]
    expected = verify.digest(entity, [body])
    check = verify.confirm(engine, client, tenant_id, entity, ids, expected, [record])
    if not isinstance(draft, ExpenseDraft):
        _refresh_stock(
            engine,
            client,
            tenant_id,
            [known.items[line.item_id] for line in draft.item_lines if line.item_id],
        )
    return Posted(entity, ids, check)


def _refresh_stock(
    engine: Engine, client: QboClient, tenant_id: UUID, qbo_ids: list[str | None]
) -> None:
    """QuickBooks changes a part's quantity on hand when it is sold (invoice) or bought (bill).

    Read those parts back so our copy shows the new count at once, instead of after the next
    webhook or scheduled sync. The post itself has already succeeded, so a failure here is only
    logged: the next sync brings the counts in line.
    """
    wanted = [i for i in qbo_ids if i]
    try:
        importer.apply_changes(engine, tenant_id, {"Item": client.items(wanted)})
    except Exception as exc:  # noqa: BLE001 - never undo a post that went through
        log.warning("documents.stock_refresh_failed", extra={"error": type(exc).__name__})


def _finish(
    engine: Engine,
    tenant_id: UUID,
    doc_id: UUID,
    status: str,
    *,
    error: str | None = None,
    posted: Posted | None = None,
    user_id: UUID | None = None,
) -> None:
    with tenant_transaction(engine, tenant_id) as conn:
        conn.execute(
            text(
                "UPDATE documents SET post_status = :s, post_error = :e, qbo_type = :t, "
                "qbo_ids = :ids, posted_at = CASE WHEN :s = 'posted' THEN now() END, "
                "posted_by = :u WHERE id = :i"
            ),
            {
                "i": doc_id,
                "s": status,
                "e": (error or "")[:300] or None,
                "t": posted.qbo_type if posted else None,
                "ids": posted.qbo_ids if posted else None,
                "u": user_id,
            },
        )


def state(conn: Connection, doc_id: UUID) -> dict[str, Any]:
    row = conn.execute(
        text(
            "SELECT draft_kind, post_status, qbo_type, qbo_ids, posted_at, post_error, "
            "verified_at, verify_note FROM documents WHERE id = :i"
        ),
        {"i": doc_id},
    ).one()
    return dict(row._mapping)
