"""Connect, check and disconnect QuickBooks Online.

The sign-in round trip:

1. POST /connect (company site, owner): makes a one-time state and returns Intuit's sign-in link.
2. Intuit sends the browser to GET /callback on the main site (Intuit only allows fixed
   redirect addresses, so it cannot point at each company's subdomain).
3. /callback reads the company from the state and sends the browser on to that company's
   GET /finish, where the user's own session cookie is present.
4. /finish checks the state belongs to this signed-in user, swaps the code for tokens, seals
   them with the company key and saves the connection.

Step 4's checks stop a "connect someone else's QuickBooks to my account" trick: a state only
works for the person who started it, once, within 10 minutes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import UUID

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import Engine, text
from starlette.concurrency import run_in_threadpool

from app.auth import service
from app.auth.permissions import Permission
from app.companies import CompanyDatabases, Directory
from app.core.keyring import TenantCipher
from app.core.logs import get_logger
from app.db.session import tenant_transaction
from app.documents import verify
from app.quickbooks import connection as qbo
from app.quickbooks import importer, retention, sync, webhooks
from app.quickbooks.client import QboApiError, QboClient
from app.quickbooks.oauth import IntuitAuthError, IntuitOAuth, IntuitUnavailable, TokenSet
from app.security import RealmIndex
from app.tenancy import SLUG_RE

from .deps import (
    Auth,
    CipherDep,
    DatabasesDep,
    DirectoryDep,
    EngineDep,
    FullSessionDep,
    RealmIndexDep,
    SettingsDep,
    client_ip,
    require,
)

router = APIRouter(prefix="/api/integrations/quickbooks", tags=["quickbooks"])
log = get_logger("parttrail.quickbooks.api")

OwnerDep = Annotated[Auth, Depends(require(Permission.MANAGE_COMPANY))]
SETTINGS_PAGE = "/settings/quickbooks"


def get_http(request: Request) -> httpx.Client:
    http: httpx.Client = request.app.state.http
    return http


HttpDep = Annotated[httpx.Client, Depends(get_http)]


def get_oauth(settings: SettingsDep, http: HttpDep) -> IntuitOAuth:
    if not settings.qbo_configured:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "QuickBooks isn't set up on this server yet."
        )
    return IntuitOAuth(
        http,
        settings.qbo_client_id,
        settings.qbo_client_secret.get_secret_value(),
        settings.qbo_callback_url,
    )


OAuthDep = Annotated[IntuitOAuth, Depends(get_oauth)]


class ConnectOut(BaseModel):
    authorize_url: str


class StatusOut(BaseModel):
    status: Literal["connected", "needs_reauth", "disconnected"]
    company_name: str | None
    environment: str | None
    connected_at: datetime | None
    data_deleted_after: datetime | None


@router.get("", response_model=StatusOut)
def connection_status(auth: FullSessionDep, engine: EngineDep) -> StatusOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        found = qbo.info(conn)
    return StatusOut(
        status=found.status,
        company_name=found.company_name,
        environment=found.environment,
        connected_at=found.connected_at,
        data_deleted_after=found.data_deleted_after,
    )


@router.post("/connect", response_model=ConnectOut)
def connect(auth: OwnerDep, engine: EngineDep, oauth: OAuthDep) -> ConnectOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        state = qbo.new_state(conn, auth.tenant.id, auth.tenant.slug, auth.session.user_id)
    return ConnectOut(authorize_url=oauth.authorize_url(state))


@router.get("/callback")
def callback(
    settings: SettingsDep,
    directory: DirectoryDep,
    state: str = "",
    code: str = "",
    realm_id: Annotated[str, Query(alias="realmId")] = "",
    error: str = "",
) -> RedirectResponse:
    """Intuit lands here on the main site; send the browser on to the company's own site."""
    parts = qbo.split_state(state)
    if parts is None or not SLUG_RE.match(parts[0]):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This QuickBooks link is not valid.")
    slug = parts[0]
    if directory.by_slug(slug) is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This QuickBooks link is not valid.")
    query = urlencode({"state": state, "code": code, "realmId": realm_id, "error": error})
    return RedirectResponse(
        f"{settings.public_url(slug)}/api/integrations/quickbooks/finish?{query}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


def _done(settings_url: str, **params: str) -> RedirectResponse:
    return RedirectResponse(
        f"{settings_url}{SETTINGS_PAGE}?{urlencode(params)}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.get("/finish")
def finish(
    request: Request,
    auth: OwnerDep,
    settings: SettingsDep,
    engine: EngineDep,
    cipher: CipherDep,
    realm_index: RealmIndexDep,
    directory: DirectoryDep,
    oauth: OAuthDep,
    http: HttpDep,
    state: str = "",
    code: str = "",
    realm_id: Annotated[str, Query(alias="realmId")] = "",
    error: str = "",
) -> RedirectResponse:
    site = settings.public_url(auth.tenant.slug)
    parts = qbo.split_state(state)
    if parts is None or parts[0] != auth.tenant.slug:
        return _done(site, error="expired")

    # 1. Use up the state (committed even when it turns out to be bad, so it can't be retried).
    problem: str | None = None
    with tenant_transaction(engine, auth.tenant.id) as conn:
        try:
            qbo.use_state(conn, parts[1], auth.session.user_id)
        except qbo.ConnectError as err:
            problem = err.code
    if problem:
        return _done(site, error=problem)
    if error or not code or not realm_id:
        return _done(site, error="denied" if error == "access_denied" else "failed")

    # 2. Refuse a QuickBooks company that belongs elsewhere before using the code.
    with tenant_transaction(engine, auth.tenant.id) as conn:
        try:
            qbo.check_realm(conn, directory, realm_index, auth.tenant.id, realm_id)
        except qbo.ConnectError as err:
            problem = err.code
    if problem:
        return _done(site, error=problem)

    # 3. Swap the one-time code for tokens (outside any database transaction).
    try:
        token_set = oauth.exchange_code(code)
    except IntuitAuthError:
        return _done(site, error="expired")
    except IntuitUnavailable:
        return _done(site, error="intuit_unavailable")

    # 4. Save, then fetch the company name for display (nice to have, never blocks connecting).
    with tenant_transaction(engine, auth.tenant.id) as conn:
        qbo.save_connection(
            conn,
            cipher,
            realm_index,
            auth.tenant.id,
            realm_id,
            settings.qbo_environment,
            token_set,
            user_id=auth.session.user_id,
        )
        name = _company_name(http, settings.qbo_environment, realm_id, token_set)
        if name:
            qbo.set_company_name(conn, name)
        service.audit(
            conn,
            auth.tenant.id,
            "quickbooks_connected",
            actor=auth.session.user_id,
            entity="qbo_connection",
            ip=client_ip(request),
            details={"environment": settings.qbo_environment},
        )
    return _done(site, connected="1")


def _company_name(
    http: httpx.Client, environment: str, realm_id: str, token_set: TokenSet
) -> str | None:
    client = QboClient(http, environment, realm_id, lambda _force: token_set.access_token)
    try:
        name = client.company_info().get("CompanyName")
    except QboApiError:
        return None
    return str(name) if name else None


@router.post("/disconnect", status_code=status.HTTP_204_NO_CONTENT)
def disconnect(
    request: Request, auth: OwnerDep, engine: EngineDep, cipher: CipherDep, oauth: OAuthDep
) -> None:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        if not qbo.disconnect(conn, cipher, oauth, auth.tenant.id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "QuickBooks isn't connected.")
        service.audit(
            conn,
            auth.tenant.id,
            "quickbooks_disconnected",
            actor=auth.session.user_id,
            ip=client_ip(request),
        )


class DeleteDataIn(BaseModel):
    confirm: str  # the company's subdomain, typed by the owner


@router.post("/delete-data")
def delete_data(
    body: DeleteDataIn,
    request: Request,
    auth: OwnerDep,
    engine: EngineDep,
    directory: DirectoryDep,
) -> dict[str, int]:
    """Delete everything copied from QuickBooks now, instead of 30 days after disconnecting."""
    if body.confirm.strip().lower() != auth.tenant.slug:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Type your company's web address to confirm."
        )
    tenant_id = auth.tenant.id
    with tenant_transaction(engine, tenant_id) as conn:
        if qbo.info(conn).status == "connected":
            raise HTTPException(status.HTTP_409_CONFLICT, "Disconnect QuickBooks first.")
    try:
        with importer.import_lock(engine, tenant_id), tenant_transaction(engine, tenant_id) as conn:
            counts = retention.purge(conn)
            service.audit(
                conn,
                tenant_id,
                "quickbooks_data_deleted",
                actor=auth.session.user_id,
                ip=client_ip(request),
                details={"reason": "owner_request", **counts},
            )
        directory.release_realm(tenant_id)
    except importer.ImportBusy as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An import is running. Try again when it finishes."
        ) from exc
    return counts


# ---------------------------------------------------------------------------------------------
# Importing everything from QuickBooks
# ---------------------------------------------------------------------------------------------


class EntityStateOut(BaseModel):
    entity: str
    record_count: int | None
    last_full_import_at: datetime | None
    last_attempt_at: datetime | None
    last_error: str | None


class ImportStatusOut(BaseModel):
    running: bool
    synced_up_to: datetime | None  # data reflects QuickBooks as of this moment
    sync_error: str | None
    entities: list[EntityStateOut]


@router.get("/import", response_model=ImportStatusOut)
def import_status(auth: FullSessionDep, engine: EngineDep) -> ImportStatusOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        states = importer.import_state(conn)
        changes = conn.execute(
            text("SELECT last_change_sync_at, last_error FROM sync_state WHERE entity = :e"),
            {"e": importer.CHANGES},
        ).one_or_none()
    return ImportStatusOut(
        running=importer.is_running(engine, auth.tenant.id),
        synced_up_to=changes[0] if changes else None,
        sync_error=changes[1] if changes else None,
        entities=[EntityStateOut(**vars(s)) for s in states],
    )


def open_client_or_explain(
    engine: Engine, cipher: TenantCipher, oauth: IntuitOAuth, http: httpx.Client, tenant_id: UUID
) -> QboClient:
    """A QuickBooks client, or an answer the person can act on."""
    try:
        return importer.open_client(engine, cipher, oauth, http, tenant_id)
    except qbo.NotConnected as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Connect QuickBooks first.") from exc
    except qbo.NeedsReconnect as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "QuickBooks needs to be connected again."
        ) from exc
    except IntuitUnavailable as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "QuickBooks sign-in is not answering. Try again."
        ) from exc


@router.post("/import", status_code=status.HTTP_202_ACCEPTED)
def start_import(
    request: Request,
    background: BackgroundTasks,
    auth: OwnerDep,
    engine: EngineDep,
    cipher: CipherDep,
    oauth: OAuthDep,
    http: HttpDep,
) -> dict[str, bool]:
    """Copy names, parts and every transaction from QuickBooks. Safe to run again: it updates.

    Years of history can take minutes, so it runs after the response; GET /import shows
    progress. The checks a person can act on (not connected, busy) answer right away.
    """
    tenant_id = auth.tenant.id
    client = open_client_or_explain(engine, cipher, oauth, http, tenant_id)
    if importer.is_running(engine, tenant_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An import is already running for this company."
        )
    background.add_task(
        run_import, engine, tenant_id, client, auth.session.user_id, client_ip(request)
    )
    return {"started": True}


@router.post("/sync", status_code=status.HTTP_202_ACCEPTED)
def sync_now(
    background: BackgroundTasks,
    auth: OwnerDep,
    engine: EngineDep,
    cipher: CipherDep,
    oauth: OAuthDep,
    http: HttpDep,
) -> dict[str, bool]:
    """Fetch what changed in QuickBooks now, instead of waiting for the 15-minute sync. Also
    finishes any read-back check of a post that couldn't finish."""
    tenant_id = auth.tenant.id
    open_client_or_explain(engine, cipher, oauth, http, tenant_id)  # connected? say so now
    sync.request_sync(engine, tenant_id)  # a sync already running goes round once more
    background.add_task(run_sync, engine, tenant_id, cipher, oauth, http)
    return {"started": True}


def run_import(
    engine: Engine, tenant_id: UUID, client: QboClient, actor: UUID, ip: str | None
) -> None:
    """The import itself. Never raises: failures are saved in sync_state and the audit log."""
    try:
        results = importer.import_all(engine, tenant_id, client)
    except importer.ImportBusy:
        return  # another request started one between our check and now
    except Exception as exc:  # recorded per entity by the importer; audit and stop
        with tenant_transaction(engine, tenant_id) as conn:
            service.audit(
                conn,
                tenant_id,
                "quickbooks_import_failed",
                actor=actor,
                ip=ip,
                details={"error": type(exc).__name__, "quickbooks_calls": client.calls["read"]},
            )
        return
    with tenant_transaction(engine, tenant_id) as conn:
        service.audit(
            conn,
            tenant_id,
            "quickbooks_imported",
            actor=actor,
            ip=ip,
            details={
                "quickbooks_calls": client.calls["read"],
                **{
                    r.entity: {
                        "inserted": r.inserted,
                        "updated": r.updated,
                        "skipped": r.skipped,
                        "removed": r.removed,
                    }
                    for r in results
                },
            },
        )


# ---------------------------------------------------------------------------------------------
# Webhooks: QuickBooks tells us something changed
# ---------------------------------------------------------------------------------------------


@router.post("/webhooks")
async def receive_webhook(
    request: Request,
    background: BackgroundTasks,
    settings: SettingsDep,
    directory: DirectoryDep,
    databases: DatabasesDep,
    realm_index: RealmIndexDep,
    cipher: CipherDep,
    http: HttpDep,
) -> dict[str, int]:
    """Called by Intuit on the main site. Must answer within 3 seconds, so the sync itself runs
    after the response. Anything we cannot use is still answered 200, so Intuit does not hold
    back later notifications retrying one we will never accept."""
    verifier = settings.qbo_webhook_verifier.get_secret_value()
    if not verifier or not settings.qbo_configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Webhooks are not set up.")
    body = await request.body()
    if len(body) > webhooks.MAX_BODY:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Too large.")
    if not webhooks.signature_ok(body, request.headers.get("intuit-signature"), verifier):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bad signature.")
    realms = webhooks.changed_realms(body)
    targets = await run_in_threadpool(_request_syncs, directory, databases, realm_index, realms)
    oauth = get_oauth(settings, http)
    for engine, tenant_id in targets:
        background.add_task(run_sync, engine, tenant_id, cipher, oauth, http)
    return {"companies": len(targets)}


def _request_syncs(
    directory: Directory, databases: CompanyDatabases, realm_index: RealmIndex, realms: set[str]
) -> list[tuple[Engine, UUID]]:
    targets = []
    for realm in sorted(realms):
        company = directory.company_for_realm(realm_index.digest(realm))
        if company is not None:  # not ours (any more): ignore
            engine = databases.engine(company)
            sync.request_sync(engine, company.id)
            targets.append((engine, company.id))
    return targets


def run_sync(
    engine: Engine,
    tenant_id: UUID,
    cipher: TenantCipher,
    oauth: IntuitOAuth,
    http: httpx.Client,
) -> None:
    """One change sync. Never raises: problems are saved in sync_state and logged."""
    try:
        client = importer.open_client(engine, cipher, oauth, http, tenant_id)
        sync.sync_changes(engine, tenant_id, client)
        verify.recheck_all(engine, client, tenant_id)  # posts whose read-back couldn't finish
    except importer.ImportBusy:
        return  # the run in progress sees the request and goes round again
    except Exception as exc:
        log.warning("quickbooks.sync.failed", extra={"error": type(exc).__name__})
