"""People in the company: list them, invite new ones, reset a lost 2-step sign-in."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import text

from app.auth import service
from app.auth.permissions import Permission, Role, can_assign
from app.auth.service import AuthError
from app.core.config import Settings
from app.db.session import tenant_transaction

from .auth import http_error
from .deps import Auth, Email, EngineDep, SettingsDep, client_ip, require

router = APIRouter(prefix="/api/users", tags=["users"])

ManagerDep = Annotated[Auth, Depends(require(Permission.MANAGE_USERS))]


class UserOut(BaseModel):
    id: UUID
    email: str
    full_name: str
    role: Role
    is_active: bool
    totp_enabled: bool
    last_login_at: datetime | None
    last_active_at: datetime | None = None  # last sign-in or last page they used, the later


class InviteIn(BaseModel):
    email: Email
    role: Role


class InviteOut(BaseModel):
    invite_url: str
    expires_at: datetime


@router.get("", response_model=list[UserOut])
def list_users(auth: ManagerDep, engine: EngineDep) -> list[UserOut]:
    with tenant_transaction(engine, auth.tenant.id) as conn:
        rows = conn.execute(
            text(
                "SELECT u.id, u.email, u.full_name, u.role, u.is_active, u.totp_enabled, "
                "u.last_login_at, greatest(u.last_login_at, (SELECT max(s.last_seen_at) "
                "FROM sessions s WHERE s.user_id = u.id)) AS last_active_at "
                "FROM users u ORDER BY lower(u.full_name), u.email"
            )
        ).all()
    return [UserOut.model_validate(row._asdict()) for row in rows]


def invite_url(settings: Settings, slug: str, token: str) -> str:
    # The token sits after "#", so it never reaches server logs or Referer headers.
    return f"{settings.public_url(slug)}/accept-invite#token={token}"


@router.post("/invites", response_model=InviteOut, status_code=status.HTTP_201_CREATED)
def invite_user(
    body: InviteIn, request: Request, auth: ManagerDep, engine: EngineDep, settings: SettingsDep
) -> InviteOut:
    if not can_assign(auth.session.role, body.role):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role can't give that role.")
    error: AuthError | None = None
    with tenant_transaction(engine, auth.tenant.id) as conn:
        try:
            token, expires = service.create_invite(
                conn,
                auth.tenant.id,
                body.email,
                body.role,
                auth.session.user_id,
                ip=client_ip(request),
            )
        except AuthError as err:
            error = err
    if error is not None:
        raise http_error(error)
    return InviteOut(
        invite_url=invite_url(settings, auth.tenant.slug, token),
        expires_at=expires,
    )


@router.post("/{user_id}/reset-2fa", status_code=status.HTTP_204_NO_CONTENT)
def reset_two_step(user_id: UUID, request: Request, auth: ManagerDep, engine: EngineDep) -> None:
    """For someone who lost the phone with their authenticator app (and their recovery codes):
    turns off their 2-step sign-in and signs them out everywhere. Check it's really them first."""
    if user_id == auth.session.user_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "To reset your own, sign out and use one of your recovery codes.",
        )
    with tenant_transaction(engine, auth.tenant.id) as conn:
        role = conn.execute(
            text("SELECT role FROM users WHERE id = :u"), {"u": user_id}
        ).scalar_one_or_none()
        if role is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "That person isn't on your team.")
        if not can_assign(auth.session.role, Role(role)):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "Your role can't reset that person's sign-in."
            )
        service.reset_totp(
            conn, auth.tenant.id, user_id, actor=auth.session.user_id, ip=client_ip(request)
        )
