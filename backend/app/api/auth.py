"""Sign in, 2FA, sign out, accept invite, and who-am-I."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.auth import service
from app.auth.permissions import ROLE_PERMISSIONS, ROLES_REQUIRING_2FA
from app.auth.service import AuthError, MfaState, NewSession
from app.auth.throttle import Throttle
from app.core.config import Settings
from app.core.passwords import PasswordPolicyError
from app.db.session import tenant_transaction

from .deps import (
    AnySessionDep,
    CipherDep,
    Email,
    EngineDep,
    SettingsDep,
    SetupSessionDep,
    TenantDep,
    ThrottleDep,
    clear_session_cookies,
    client_ip,
    set_session_cookies,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

ERROR_STATUS = {
    "invalid_credentials": status.HTTP_401_UNAUTHORIZED,
    "invalid_code": status.HTTP_401_UNAUTHORIZED,
    "locked": status.HTTP_429_TOO_MANY_REQUESTS,
    "invite_invalid": status.HTTP_410_GONE,
    "user_exists": status.HTTP_409_CONFLICT,
    "already_enabled": status.HTTP_409_CONFLICT,
    "no_secret": status.HTTP_400_BAD_REQUEST,
}


# Failures that count towards the limit per network address (app/auth/throttle.py).
COUNTED = frozenset({"invalid_credentials", "invalid_code", "invite_invalid"})


def _guard(throttle: Throttle, key: tuple[object, ...]) -> None:
    wait = throttle.wait(key)
    if wait:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed sign-ins from your network. Try again in a few minutes.",
            headers={"Retry-After": str(wait)},
        )


def _count(throttle: Throttle, key: tuple[object, ...], error: AuthError | None) -> None:
    if error is not None and error.code in COUNTED:
        throttle.failed(key)


def http_error(err: AuthError) -> HTTPException:
    return HTTPException(ERROR_STATUS.get(err.code, status.HTTP_400_BAD_REQUEST), err.message)


class LoginIn(BaseModel):
    email: Email
    password: str = Field(min_length=1, max_length=256)


class CodeIn(BaseModel):
    # 6 digits from the app, or a recovery code like "abcd-efgh-jkmn" (spaces allowed).
    code: str = Field(min_length=6, max_length=20)


class AcceptInviteIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    full_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=256)


class LoginOut(BaseModel):
    status: Literal["ok", "mfa_required", "mfa_setup_required"]
    csrf_token: str
    # Only when 2FA was just turned on: shown once, never again.
    recovery_codes: list[str] | None = None


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class MeOut(BaseModel):
    email: str
    full_name: str
    role: str
    permissions: list[str]
    mfa_state: str
    totp_enabled: bool
    tenant_slug: str


class AcceptInviteOut(BaseModel):
    status: Literal["ok"]
    must_set_up_2fa: bool


STATUS_FOR_STATE = {
    MfaState.COMPLETE: "ok",
    MfaState.PENDING: "mfa_required",
    MfaState.SETUP_REQUIRED: "mfa_setup_required",
}


def _issue(
    response: Response, settings: Settings, new: NewSession, codes: list[str] | None = None
) -> LoginOut:
    max_age = int((new.expires_at - service.now_utc()).total_seconds())
    set_session_cookies(response, settings, new.token, new.csrf_token, max_age)
    return LoginOut(
        status=STATUS_FOR_STATE[new.mfa_state],  # type: ignore[arg-type]
        csrf_token=new.csrf_token,
        recovery_codes=codes,
    )


@router.post("/login", response_model=LoginOut)
def login(
    body: LoginIn,
    request: Request,
    response: Response,
    tenant: TenantDep,
    settings: SettingsDep,
    engine: EngineDep,
    throttle: ThrottleDep,
) -> LoginOut:
    ip, ua = client_ip(request), request.headers.get("user-agent")
    key = (ip, tenant.id)
    _guard(throttle, key)
    error: AuthError | None = None
    # Failures are recorded (lockout counter, audit) so the transaction must commit even then.
    with tenant_transaction(engine, tenant.id) as conn:
        try:
            user_id, role, totp_enabled = service.authenticate(
                conn, tenant.id, body.email, body.password, ip=ip
            )
        except AuthError as err:
            error = err
        else:
            state = service.state_after_password(role, totp_enabled)
            new = service.create_session(
                conn, settings, tenant.id, user_id, state, ip=ip, user_agent=ua
            )
            if state is MfaState.COMPLETE:
                service.audit(conn, tenant.id, "login_succeeded", actor=user_id, ip=ip)
    _count(throttle, key, error)
    if error is not None:
        raise http_error(error)
    return _issue(response, settings, new)


@router.post("/login/verify", response_model=LoginOut)
def verify_code(
    body: CodeIn,
    request: Request,
    response: Response,
    auth: AnySessionDep,
    settings: SettingsDep,
    engine: EngineDep,
    cipher: CipherDep,
    throttle: ThrottleDep,
) -> LoginOut:
    if auth.session.mfa_state is not MfaState.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "You're already signed in.")
    ip, ua = client_ip(request), request.headers.get("user-agent")
    key = (ip, auth.tenant.id)
    _guard(throttle, key)
    error: AuthError | None = None
    with tenant_transaction(engine, auth.tenant.id) as conn:
        if service.is_locked(conn, auth.session.user_id):
            service.end_session(conn, auth.token)
            error = AuthError("locked", "Too many wrong attempts. Try again in 15 minutes.")
        else:
            state = MfaState.COMPLETE
            try:
                if service.is_recovery_code(body.code):
                    # The app is gone: 2FA goes off, and owners set up a new app next.
                    service.use_recovery_code(
                        conn, auth.tenant.id, auth.session.user_id, body.code, ip=ip
                    )
                    state = service.state_after_password(auth.session.role, totp_enabled=False)
                else:
                    service.check_totp(
                        conn, cipher, auth.tenant.id, auth.session.user_id, body.code, ip=ip
                    )
            except AuthError as err:
                error = err
            else:
                new = service.rotate_session(
                    conn, settings, auth.token, auth.session, state, ip=ip, user_agent=ua
                )
                if state is MfaState.COMPLETE:
                    service.audit(
                        conn, auth.tenant.id, "login_succeeded", actor=auth.session.user_id, ip=ip
                    )
    _count(throttle, key, error)
    if error is not None:
        raise http_error(error)
    return _issue(response, settings, new)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    auth: AnySessionDep,
    settings: SettingsDep,
    engine: EngineDep,
) -> None:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        service.end_session(conn, auth.token)
        service.audit(
            conn, auth.tenant.id, "logout", actor=auth.session.user_id, ip=client_ip(request)
        )
    clear_session_cookies(response, settings)


@router.get("/me", response_model=MeOut)
def me(auth: AnySessionDep) -> MeOut:
    s = auth.session
    return MeOut(
        email=s.email,
        full_name=s.full_name,
        role=s.role.value,
        permissions=sorted(p.value for p in ROLE_PERMISSIONS[s.role])
        if s.mfa_state is MfaState.COMPLETE
        else [],
        mfa_state=s.mfa_state.value,
        totp_enabled=s.totp_enabled,
        tenant_slug=auth.tenant.slug,
    )


@router.post("/2fa/setup", response_model=TotpSetupOut)
def totp_setup(auth: SetupSessionDep, engine: EngineDep, cipher: CipherDep) -> TotpSetupOut:
    error: AuthError | None = None
    with tenant_transaction(engine, auth.tenant.id) as conn:
        try:
            secret, uri = service.start_totp_setup(conn, cipher, auth.session)
        except AuthError as err:
            error = err
    if error is not None:
        raise http_error(error)
    return TotpSetupOut(secret=secret, otpauth_uri=uri)


@router.post("/2fa/enable", response_model=LoginOut)
def totp_enable(
    body: CodeIn,
    request: Request,
    response: Response,
    auth: SetupSessionDep,
    settings: SettingsDep,
    engine: EngineDep,
    cipher: CipherDep,
    throttle: ThrottleDep,
) -> LoginOut:
    if auth.session.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "Two-step sign-in is already on.")
    ip, ua = client_ip(request), request.headers.get("user-agent")
    key = (ip, auth.tenant.id)
    _guard(throttle, key)
    error: AuthError | None = None
    with tenant_transaction(engine, auth.tenant.id) as conn:
        try:
            codes = service.enable_totp(conn, cipher, auth.session, body.code, ip=ip)
        except AuthError as err:
            error = err
        else:
            # Privileges went up: issue a fresh session and drop any others for this user.
            service.end_all_sessions(conn, auth.session.user_id)
            new = service.create_session(
                conn,
                settings,
                auth.tenant.id,
                auth.session.user_id,
                MfaState.COMPLETE,
                ip=ip,
                user_agent=ua,
            )
    _count(throttle, key, error)
    if error is not None:
        raise http_error(error)
    return _issue(response, settings, new, codes)


@router.post("/accept-invite", response_model=AcceptInviteOut)
def accept_invite(
    body: AcceptInviteIn,
    request: Request,
    tenant: TenantDep,
    engine: EngineDep,
    throttle: ThrottleDep,
) -> AcceptInviteOut:
    key = (client_ip(request), tenant.id)
    _guard(throttle, key)
    error: AuthError | None = None
    with tenant_transaction(engine, tenant.id) as conn:
        try:
            _, role = service.accept_invite(
                conn, tenant.id, body.token, body.full_name, body.password, ip=client_ip(request)
            )
        except PasswordPolicyError as err:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(err)) from err
        except AuthError as err:
            error = err
    _count(throttle, key, error)
    if error is not None:
        raise http_error(error)
    return AcceptInviteOut(status="ok", must_set_up_2fa=role in ROLES_REQUIRING_2FA)
