"""Request dependencies: which company, who is signed in, and what they may do."""

from __future__ import annotations

import hmac
import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, Response, status
from pydantic import AfterValidator
from sqlalchemy import Engine

from app.auth.permissions import Permission, can
from app.auth.service import MfaState, SessionInfo, load_session
from app.auth.throttle import Throttle
from app.companies import Company, CompanyDatabases, Directory
from app.core import tokens
from app.core.config import Environment, Settings
from app.core.keyring import TenantCipher
from app.core.logs import user_var
from app.db.session import tenant_transaction
from app.security import RealmIndex
from app.tenancy import UnknownHostError, parse_host

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


def _check_email(value: str) -> str:
    value = value.strip()
    if len(value) > 254 or not _EMAIL_RE.match(value):
        raise ValueError("Enter a valid email address.")
    return value


Email = Annotated[str, AfterValidator(_check_email)]

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_HEADER = "X-CSRF-Token"


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_directory(request: Request) -> Directory:
    directory: Directory = request.app.state.directory
    return directory


def get_databases(request: Request) -> CompanyDatabases:
    databases: CompanyDatabases = request.app.state.databases
    return databases


def get_cipher(request: Request) -> TenantCipher:
    cipher: TenantCipher = request.app.state.cipher
    return cipher


SettingsDep = Annotated[Settings, Depends(get_settings)]
DirectoryDep = Annotated[Directory, Depends(get_directory)]
DatabasesDep = Annotated[CompanyDatabases, Depends(get_databases)]
CipherDep = Annotated[TenantCipher, Depends(get_cipher)]


def get_throttle(request: Request) -> Throttle:
    throttle: Throttle = request.app.state.sign_in_throttle
    return throttle


ThrottleDep = Annotated[Throttle, Depends(get_throttle)]


def get_realm_index(request: Request) -> RealmIndex:
    index: RealmIndex = request.app.state.realm_index
    return index


RealmIndexDep = Annotated[RealmIndex, Depends(get_realm_index)]


def client_ip(request: Request) -> str | None:
    """The caller's IP address (audit log, sign-in limit), or None if it isn't a valid address.

    Behind the hosting's edge the real address arrives in a header the edge always overwrites
    (PARTTRAIL_CLIENT_IP_HEADER; do-connecting-ip on DigitalOcean), so a visitor can't forge
    it. No header is trusted unless configured: elsewhere the connection's address is used.
    """
    header = request.app.state.settings.client_ip_header
    socket = request.client.host if request.client else ""
    raw = (request.headers.get(header) if header else None) or socket
    try:
        return str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        return None


# ---------------------------------------------------------------------------------------------
# Cookies
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CookieNames:
    session: str
    csrf: str
    secure: bool


def cookie_names(settings: Settings) -> CookieNames:
    # __Host- cookies are locked to the exact company subdomain and must be Secure.
    # Plain names in local development, where the app runs over http://acme.localhost.
    if settings.environment is Environment.DEVELOPMENT:
        return CookieNames("pt_session", "pt_csrf", secure=False)
    return CookieNames("__Host-pt_session", "__Host-pt_csrf", secure=True)


def set_session_cookies(
    response: Response, settings: Settings, token: str, csrf: str, max_age: int
) -> None:
    names = cookie_names(settings)
    response.set_cookie(
        names.session,
        token,
        max_age=max_age,
        path="/",
        secure=names.secure,
        httponly=True,
        samesite="lax",
    )
    # Readable by the web app so it can echo it in the X-CSRF-Token header.
    response.set_cookie(
        names.csrf,
        csrf,
        max_age=max_age,
        path="/",
        secure=names.secure,
        httponly=False,
        samesite="lax",
    )


def clear_session_cookies(response: Response, settings: Settings) -> None:
    names = cookie_names(settings)
    for name in (names.session, names.csrf):
        response.delete_cookie(name, path="/", secure=names.secure, samesite="lax")


# ---------------------------------------------------------------------------------------------
# Tenant from host
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tenant:
    id: UUID
    slug: str
    company: Company


def get_tenant(request: Request, settings: SettingsDep, directory: DirectoryDep) -> Tenant:
    try:
        info = parse_host(request.headers.get("host", ""), settings.base_domain)
    except UnknownHostError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown host.") from exc
    if info.slug is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Open your company's own address.")
    company = directory.by_slug(info.slug)
    if company is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We couldn't find that company.")
    return Tenant(id=company.id, slug=company.slug, company=company)


TenantDep = Annotated[Tenant, Depends(get_tenant)]


def get_engine(tenant: TenantDep, databases: DatabasesDep) -> Engine:
    """The company's own database, for the company named by the request's host."""
    return databases.engine(tenant.company)


EngineDep = Annotated[Engine, Depends(get_engine)]


# ---------------------------------------------------------------------------------------------
# Session and permissions
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Auth:
    tenant: Tenant
    session: SessionInfo
    token: str


def _load(request: Request, tenant: Tenant, settings: Settings, engine: Engine) -> Auth:
    token = request.cookies.get(cookie_names(settings).session)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in.")
    with tenant_transaction(engine, tenant.id) as conn:
        session = load_session(conn, settings, token)
    if session is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Your session has ended. Please sign in.")
    user_var.set(str(session.user_id))
    request.state.user_id = str(session.user_id)
    if request.method in UNSAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        if not sent or not hmac.compare_digest(tokens.token_hash(sent), session.csrf_hash):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "Security check failed. Reload the page."
            )
    return Auth(tenant=tenant, session=session, token=token)


def any_session(
    request: Request, tenant: TenantDep, settings: SettingsDep, engine: EngineDep
) -> Auth:
    """Any signed-in session, including one still waiting for 2FA."""
    return _load(request, tenant, settings, engine)


def session_allowing_2fa_setup(
    request: Request, tenant: TenantDep, settings: SettingsDep, engine: EngineDep
) -> Auth:
    auth = _load(request, tenant, settings, engine)
    if auth.session.mfa_state is MfaState.PENDING:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Enter your 2FA code first.")
    return auth


def full_session(
    request: Request, tenant: TenantDep, settings: SettingsDep, engine: EngineDep
) -> Auth:
    """A fully signed-in session: password and (where required) 2FA done."""
    auth = _load(request, tenant, settings, engine)
    if auth.session.mfa_state is MfaState.PENDING:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Enter your 2FA code first.")
    if auth.session.mfa_state is MfaState.SETUP_REQUIRED:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Turn on two-step sign-in to continue.")
    return auth


AnySessionDep = Annotated[Auth, Depends(any_session)]
SetupSessionDep = Annotated[Auth, Depends(session_allowing_2fa_setup)]
FullSessionDep = Annotated[Auth, Depends(full_session)]


def require(permission: Permission) -> Callable[[Auth], Auth]:
    def check(auth: FullSessionDep) -> Auth:
        if not can(auth.session.role, permission):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role can't do that.")
        return auth

    return check
