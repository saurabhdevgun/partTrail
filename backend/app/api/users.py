"""People in the company: list them and invite new ones."""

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
                "SELECT id, email, full_name, role, is_active, totp_enabled, last_login_at "
                "FROM users ORDER BY lower(full_name), email"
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
