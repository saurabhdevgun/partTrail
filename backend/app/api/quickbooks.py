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

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.auth import service
from app.auth.permissions import Permission
from app.db.session import no_tenant_transaction, tenant_transaction
from app.quickbooks import connection as qbo
from app.quickbooks import importer
from app.quickbooks.client import QboApiError, QboClient
from app.quickbooks.oauth import IntuitAuthError, IntuitOAuth, IntuitUnavailable, TokenSet
from app.tenancy import SLUG_RE

from .deps import (
    Auth,
    CipherDep,
    EngineDep,
    FullSessionDep,
    SettingsDep,
    client_ip,
    require,
)

router = APIRouter(prefix="/api/integrations/quickbooks", tags=["quickbooks"])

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


@router.get("", response_model=StatusOut)
def connection_status(auth: FullSessionDep, engine: EngineDep) -> StatusOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        found = qbo.info(conn)
    return StatusOut(
        status=found.status,
        company_name=found.company_name,
        environment=found.environment,
        connected_at=found.connected_at,
    )


@router.post("/connect", response_model=ConnectOut)
def connect(auth: OwnerDep, engine: EngineDep, oauth: OAuthDep) -> ConnectOut:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        state = qbo.new_state(conn, auth.tenant.id, auth.tenant.slug, auth.session.user_id)
    return ConnectOut(authorize_url=oauth.authorize_url(state))


@router.get("/callback")
def callback(
    settings: SettingsDep,
    engine: EngineDep,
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
    with no_tenant_transaction(engine) as conn:
        exists = conn.execute(text("SELECT tenant_id_for_slug(:s)"), {"s": slug}).scalar_one()
    if exists is None:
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
            qbo.check_realm(conn, auth.tenant.id, realm_id)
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
        qbo.save_tokens(
            conn,
            cipher,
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
            entity_id=realm_id,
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


# ---------------------------------------------------------------------------------------------
# Importing customers, vendors and parts
# ---------------------------------------------------------------------------------------------


class EntityImportOut(BaseModel):
    entity: str
    fetched: int
    inserted: int
    updated: int
    skipped: int


class ImportOut(BaseModel):
    results: list[EntityImportOut]
    quickbooks_calls: int


class EntityStateOut(BaseModel):
    entity: str
    record_count: int | None
    last_full_import_at: datetime | None
    last_attempt_at: datetime | None
    last_error: str | None


@router.get("/import", response_model=list[EntityStateOut])
def import_status(auth: FullSessionDep, engine: EngineDep) -> list[EntityStateOut]:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        states = importer.import_state(conn)
    return [EntityStateOut(**vars(s)) for s in states]


@router.post("/import", response_model=ImportOut)
def run_import(
    request: Request,
    auth: OwnerDep,
    engine: EngineDep,
    cipher: CipherDep,
    oauth: OAuthDep,
    http: HttpDep,
) -> ImportOut:
    """Copy customers, vendors and parts from QuickBooks. Safe to run again: it updates."""
    tenant_id = auth.tenant.id
    try:
        client = importer.open_client(engine, cipher, oauth, http, tenant_id)
        results = importer.import_master_data(engine, tenant_id, client)
    except qbo.NotConnected as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Connect QuickBooks first.") from exc
    except qbo.NeedsReconnect as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "QuickBooks needs to be connected again."
        ) from exc
    except importer.ImportBusy as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An import is already running for this company."
        ) from exc
    except IntuitUnavailable as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "QuickBooks sign-in is not answering. Try again."
        ) from exc
    except QboApiError as exc:
        with tenant_transaction(engine, tenant_id) as conn:
            service.audit(
                conn,
                tenant_id,
                "quickbooks_import_failed",
                actor=auth.session.user_id,
                ip=client_ip(request),
                details={"status": exc.status, "code": exc.code},
            )
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "QuickBooks returned an error part way through. What was copied is kept; "
            "running the import again continues where it left off.",
        ) from exc

    with tenant_transaction(engine, tenant_id) as conn:
        service.audit(
            conn,
            tenant_id,
            "quickbooks_imported",
            actor=auth.session.user_id,
            ip=client_ip(request),
            details={
                r.entity: {"inserted": r.inserted, "updated": r.updated, "skipped": r.skipped}
                for r in results
            },
        )
    return ImportOut(
        results=[EntityImportOut(**vars(r)) for r in results],
        quickbooks_calls=client.calls["read"],
    )
