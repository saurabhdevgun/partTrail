"""Login, sessions, 2FA and invites. Every function runs inside a tenant_transaction()."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from app.auth.permissions import ROLES_REQUIRING_2FA, Role
from app.core import passwords, tokens, totp
from app.core.config import Settings
from app.core.keyring import TenantCipher
from app.core.logs import get_logger
from app.db.keystore import DbKeyStore
from app.security import totp_context

audit_log = get_logger("parttrail.audit")

MAX_FAILED_ATTEMPTS = 5
LOCKOUT = timedelta(minutes=15)
PENDING_MFA_LIFETIME = timedelta(minutes=5)
INVITE_LIFETIME = timedelta(days=7)
LAST_SEEN_WRITE_INTERVAL = timedelta(seconds=60)


class MfaState(StrEnum):
    COMPLETE = "complete"
    PENDING = "pending"
    SETUP_REQUIRED = "setup_required"


class AuthError(Exception):
    """A login or account action was refused. `message` is safe to show to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


INVALID_LOGIN = AuthError("invalid_credentials", "Wrong email or password.")


@dataclass(frozen=True)
class SessionInfo:
    tenant_id: UUID
    user_id: UUID
    email: str
    full_name: str
    role: Role
    mfa_state: MfaState
    totp_enabled: bool
    csrf_hash: bytes


@dataclass(frozen=True)
class NewSession:
    token: str
    csrf_token: str
    expires_at: datetime
    mfa_state: MfaState


def now_utc() -> datetime:
    return datetime.now(UTC)


def audit(
    conn: Connection,
    tenant_id: UUID,
    action: str,
    *,
    actor: UUID | None = None,
    entity: str | None = None,
    entity_id: str | None = None,
    ip: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    audit_log.info(
        f"audit.{action}",
        extra={
            "tenant_id": str(tenant_id),
            "actor": str(actor) if actor else None,
            "entity": entity,
            "entity_id": entity_id,
            "ip": ip,
            "details": details or {},
        },
    )
    conn.execute(
        text(
            "INSERT INTO audit_log (tenant_id, actor_user_id, action, entity, entity_id, ip, "
            "details) VALUES (:t, :a, :action, :e, :eid, :ip, CAST(:d AS jsonb))"
        ),
        {
            "t": tenant_id,
            "a": actor,
            "action": action,
            "e": entity,
            "eid": entity_id,
            "ip": ip,
            "d": json.dumps(details or {}),
        },
    )


# ---------------------------------------------------------------------------------------------
# Password login
# ---------------------------------------------------------------------------------------------


def authenticate(
    conn: Connection, tenant_id: UUID, email: str, password: str, *, ip: str | None = None
) -> tuple[UUID, Role, bool]:
    """Check email + password. Returns (user_id, role, totp_enabled) or raises AuthError."""
    now = now_utc()
    row = conn.execute(
        text(
            "SELECT id, role, password_hash, totp_enabled, failed_login_count, locked_until "
            "FROM users WHERE email = :e AND is_active FOR UPDATE"
        ),
        {"e": email.strip()},
    ).one_or_none()

    if row is None or row.password_hash is None:
        passwords.verify_password(password, passwords.DUMMY_HASH)  # same time as a real check
        audit(conn, tenant_id, "login_failed", ip=ip, details={"reason": "unknown_email"})
        raise INVALID_LOGIN

    if row.locked_until is not None and row.locked_until > now:
        audit(conn, tenant_id, "login_blocked", actor=row.id, ip=ip)
        raise AuthError("locked", "Too many wrong attempts. Try again in 15 minutes.")

    if not passwords.verify_password(password, row.password_hash):
        register_failure(conn, tenant_id, row.id, row.failed_login_count, ip=ip)
        raise INVALID_LOGIN

    new_hash = (
        passwords.hash_password(password) if passwords.needs_rehash(row.password_hash) else None
    )
    conn.execute(
        text(
            "UPDATE users SET failed_login_count = 0, locked_until = NULL, "
            "password_hash = coalesce(:h, password_hash) WHERE id = :u"
        ),
        {"u": row.id, "h": new_hash},
    )
    return row.id, Role(row.role), row.totp_enabled


def register_failure(
    conn: Connection, tenant_id: UUID, user_id: UUID, failed_so_far: int, *, ip: str | None
) -> None:
    failures = failed_so_far + 1
    if failures >= MAX_FAILED_ATTEMPTS:
        conn.execute(
            text("UPDATE users SET failed_login_count = 0, locked_until = :until WHERE id = :u"),
            {"u": user_id, "until": now_utc() + LOCKOUT},
        )
        audit(conn, tenant_id, "account_locked", actor=user_id, ip=ip)
    else:
        conn.execute(
            text("UPDATE users SET failed_login_count = :n WHERE id = :u"),
            {"u": user_id, "n": failures},
        )
    audit(conn, tenant_id, "login_failed", actor=user_id, ip=ip, details={"reason": "bad_secret"})


def state_after_password(role: Role, totp_enabled: bool) -> MfaState:
    if totp_enabled:
        return MfaState.PENDING
    if role in ROLES_REQUIRING_2FA:
        return MfaState.SETUP_REQUIRED
    return MfaState.COMPLETE


# ---------------------------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------------------------


def create_session(
    conn: Connection,
    settings: Settings,
    tenant_id: UUID,
    user_id: UUID,
    state: MfaState,
    *,
    ip: str | None = None,
    user_agent: str | None = None,
) -> NewSession:
    token, csrf = tokens.new_token(), tokens.new_token()
    now = now_utc()
    lifetime = (
        PENDING_MFA_LIFETIME
        if state is MfaState.PENDING
        else timedelta(hours=settings.session_absolute_hours)
    )
    conn.execute(
        text(
            "INSERT INTO sessions (id_hash, tenant_id, user_id, csrf_hash, mfa_state, "
            "created_at, last_seen_at, expires_at, ip, user_agent) "
            "VALUES (:id, :t, :u, :csrf, :state, :now, :now, :exp, :ip, :ua)"
        ),
        {
            "id": tokens.token_hash(token),
            "t": tenant_id,
            "u": user_id,
            "csrf": tokens.token_hash(csrf),
            "state": state.value,
            "now": now,
            "exp": now + lifetime,
            "ip": ip,
            "ua": (user_agent or "")[:300],
        },
    )
    if state is MfaState.COMPLETE:
        conn.execute(
            text("UPDATE users SET last_login_at = :now WHERE id = :u"), {"now": now, "u": user_id}
        )
    return NewSession(token, csrf, now + lifetime, state)


def load_session(conn: Connection, settings: Settings, token: str) -> SessionInfo | None:
    now = now_utc()
    row = conn.execute(
        text(
            "SELECT s.tenant_id, s.user_id, s.csrf_hash, s.mfa_state, s.last_seen_at, "
            "u.email, u.full_name, u.role, u.totp_enabled "
            "FROM sessions s JOIN users u ON u.tenant_id = s.tenant_id AND u.id = s.user_id "
            "WHERE s.id_hash = :id AND s.expires_at > :now AND s.last_seen_at > :idle "
            "AND u.is_active"
        ),
        {
            "id": tokens.token_hash(token),
            "now": now,
            "idle": now - timedelta(minutes=settings.session_idle_minutes),
        },
    ).one_or_none()
    if row is None:
        return None
    if now - row.last_seen_at > LAST_SEEN_WRITE_INTERVAL:
        conn.execute(
            text("UPDATE sessions SET last_seen_at = :now WHERE id_hash = :id"),
            {"now": now, "id": tokens.token_hash(token)},
        )
    return SessionInfo(
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        email=str(row.email),
        full_name=row.full_name,
        role=Role(row.role),
        mfa_state=MfaState(row.mfa_state),
        totp_enabled=row.totp_enabled,
        csrf_hash=bytes(row.csrf_hash),
    )


def end_session(conn: Connection, token: str) -> None:
    conn.execute(text("DELETE FROM sessions WHERE id_hash = :id"), {"id": tokens.token_hash(token)})


def end_all_sessions(conn: Connection, user_id: UUID) -> None:
    conn.execute(text("DELETE FROM sessions WHERE user_id = :u"), {"u": user_id})


def rotate_session(
    conn: Connection,
    settings: Settings,
    old_token: str,
    session: SessionInfo,
    state: MfaState,
    *,
    ip: str | None = None,
    user_agent: str | None = None,
) -> NewSession:
    """Replace the session with a new token when its privileges go up (fixation defence)."""
    end_session(conn, old_token)
    return create_session(
        conn, settings, session.tenant_id, session.user_id, state, ip=ip, user_agent=user_agent
    )


# ---------------------------------------------------------------------------------------------
# 2FA
# ---------------------------------------------------------------------------------------------


def start_totp_setup(
    conn: Connection, cipher: TenantCipher, session: SessionInfo
) -> tuple[str, str]:
    """Create a new secret (not active until confirmed). Returns (secret, otpauth URI)."""
    if session.totp_enabled:
        raise AuthError("already_enabled", "Two-step sign-in is already on.")
    secret = totp.new_secret()
    sealed = cipher.seal(
        DbKeyStore(conn),
        session.tenant_id,
        secret.encode(),
        totp_context(session.tenant_id, str(session.user_id)),
    )
    conn.execute(
        text("UPDATE users SET totp_secret_enc = :s, totp_last_step = NULL WHERE id = :u"),
        {"s": sealed, "u": session.user_id},
    )
    return secret, totp.provisioning_uri(secret, session.email)


def check_totp(
    conn: Connection,
    cipher: TenantCipher,
    tenant_id: UUID,
    user_id: UUID,
    code: str,
    *,
    ip: str | None = None,
) -> None:
    """Verify a code against the user's secret and record its time step. Raises AuthError."""
    row = conn.execute(
        text(
            "SELECT totp_secret_enc, totp_last_step, failed_login_count FROM users "
            "WHERE id = :u FOR UPDATE"
        ),
        {"u": user_id},
    ).one()
    if row.totp_secret_enc is None:
        raise AuthError("no_secret", "Start two-step sign-in setup first.")
    store, context = DbKeyStore(conn), totp_context(tenant_id, str(user_id))
    sealed = bytes(row.totp_secret_enc)
    secret = cipher.open(store, tenant_id, sealed, context).decode()
    if cipher.needs_reseal(store, tenant_id, sealed):
        # Values from before Day 4, or from an older key version, move to the current key.
        conn.execute(
            text("UPDATE users SET totp_secret_enc = :s WHERE id = :u"),
            {"s": cipher.seal(store, tenant_id, secret.encode(), context), "u": user_id},
        )
    step = totp.verify(secret, code, last_used_step=row.totp_last_step)
    if step is None:
        register_failure(conn, tenant_id, user_id, row.failed_login_count, ip=ip)
        raise AuthError("invalid_code", "That code didn't work. Check your app and try again.")
    conn.execute(
        text("UPDATE users SET totp_last_step = :s, failed_login_count = 0 WHERE id = :u"),
        {"s": step, "u": user_id},
    )


def enable_totp(
    conn: Connection,
    cipher: TenantCipher,
    session: SessionInfo,
    code: str,
    *,
    ip: str | None = None,
) -> list[str]:
    """Turn 2FA on once the first code checks out. Returns fresh recovery codes, shown once."""
    check_totp(conn, cipher, session.tenant_id, session.user_id, code, ip=ip)
    conn.execute(text("UPDATE users SET totp_enabled = true WHERE id = :u"), {"u": session.user_id})
    audit(conn, session.tenant_id, "2fa_enabled", actor=session.user_id, ip=ip)
    return new_recovery_codes(conn, session.tenant_id, session.user_id)


# Recovery codes: for when the phone with the authenticator app is lost, wiped or replaced.
# Each is 12 characters from an alphabet without look-alikes (no 0/o, 1/l/i): about 59 bits.
RECOVERY_CODE_COUNT = 10
RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
RECOVERY_CODE_LENGTH = 12
_SEPARATORS = re.compile(r"[\s-]")


def _recovery_hash(user_id: UUID, code: str) -> bytes:
    normalized = _SEPARATORS.sub("", code).lower()
    return hashlib.sha256(f"{user_id}:{normalized}".encode()).digest()


def is_recovery_code(code: str) -> bool:
    """A 6-digit code comes from the app; anything else typed at that step is a recovery code."""
    return not re.fullmatch(r"\d{6}", _SEPARATORS.sub("", code))


def new_recovery_codes(conn: Connection, tenant_id: UUID, user_id: UUID) -> list[str]:
    """Replace the person's recovery codes. The codes themselves are never stored."""
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_LENGTH))
        codes.append(f"{raw[:4]}-{raw[4:8]}-{raw[8:]}")
    conn.execute(text("DELETE FROM recovery_codes WHERE user_id = :u"), {"u": user_id})
    conn.execute(
        text("INSERT INTO recovery_codes (code_hash, tenant_id, user_id) VALUES (:h, :t, :u)"),
        [{"h": _recovery_hash(user_id, c), "t": tenant_id, "u": user_id} for c in codes],
    )
    return codes


def _clear_totp(conn: Connection, user_id: UUID) -> None:
    conn.execute(
        text(
            "UPDATE users SET totp_enabled = false, totp_secret_enc = NULL, "
            "totp_last_step = NULL WHERE id = :u"
        ),
        {"u": user_id},
    )
    conn.execute(text("DELETE FROM recovery_codes WHERE user_id = :u"), {"u": user_id})


def use_recovery_code(
    conn: Connection, tenant_id: UUID, user_id: UUID, code: str, *, ip: str | None = None
) -> None:
    """Sign-in with a recovery code instead of the app. It means the app is gone, so 2FA is
    switched off (and the other codes dropped): the person sets up a new app straight away when
    their role requires it. Wrong codes count towards the lockout like wrong app codes."""
    failed = conn.execute(
        text("SELECT failed_login_count FROM users WHERE id = :u FOR UPDATE"), {"u": user_id}
    ).scalar_one()
    used = conn.execute(
        text("DELETE FROM recovery_codes WHERE code_hash = :h AND user_id = :u RETURNING user_id"),
        {"h": _recovery_hash(user_id, code), "u": user_id},
    ).first()
    if used is None:
        register_failure(conn, tenant_id, user_id, failed, ip=ip)
        raise AuthError("invalid_code", "That recovery code didn't work. Check it and try again.")
    _clear_totp(conn, user_id)
    conn.execute(text("UPDATE users SET failed_login_count = 0 WHERE id = :u"), {"u": user_id})
    audit(conn, tenant_id, "2fa_recovery_code_used", actor=user_id, ip=ip)


def reset_totp(
    conn: Connection,
    tenant_id: UUID,
    user_id: UUID,
    *,
    actor: UUID | None,
    ip: str | None = None,
) -> None:
    """Someone else turns off a person's 2FA (an owner or manager, or the operator when the
    actor is None) after checking who is asking. The person is signed out everywhere and sets
    up a new app at their next sign-in, when their role requires it."""
    _clear_totp(conn, user_id)
    conn.execute(
        text("UPDATE users SET failed_login_count = 0, locked_until = NULL WHERE id = :u"),
        {"u": user_id},
    )
    end_all_sessions(conn, user_id)
    audit(
        conn,
        tenant_id,
        "2fa_reset",
        actor=actor,
        entity="user",
        entity_id=str(user_id),
        ip=ip,
        details={} if actor else {"by": "operator"},
    )


def is_locked(conn: Connection, user_id: UUID) -> bool:
    locked_until = conn.execute(
        text("SELECT locked_until FROM users WHERE id = :u"), {"u": user_id}
    ).scalar_one()
    return locked_until is not None and locked_until > now_utc()


# ---------------------------------------------------------------------------------------------
# Invites
# ---------------------------------------------------------------------------------------------


def create_invite(
    conn: Connection,
    tenant_id: UUID,
    email: str,
    role: Role,
    invited_by: UUID | None,
    *,
    ip: str | None = None,
) -> tuple[str, datetime]:
    email = email.strip()
    exists = conn.execute(text("SELECT 1 FROM users WHERE email = :e"), {"e": email}).one_or_none()
    if exists:
        raise AuthError("user_exists", "Someone with that email already has an account.")
    token = tokens.new_token()
    expires = now_utc() + INVITE_LIFETIME
    conn.execute(
        text(
            "INSERT INTO invites (token_hash, tenant_id, email, role, invited_by, expires_at) "
            "VALUES (:h, :t, :e, :r, :by, :exp)"
        ),
        {
            "h": tokens.token_hash(token),
            "t": tenant_id,
            "e": email,
            "r": role.value,
            "by": invited_by,
            "exp": expires,
        },
    )
    audit(
        conn,
        tenant_id,
        "user_invited",
        actor=invited_by,
        entity="invite",
        ip=ip,
        details={"email": email, "role": role.value},
    )
    return token, expires


def accept_invite(
    conn: Connection,
    tenant_id: UUID,
    token: str,
    full_name: str,
    password: str,
    *,
    ip: str | None = None,
) -> tuple[UUID, Role]:
    row = conn.execute(
        text(
            "SELECT email, role, expires_at, used_at FROM invites WHERE token_hash = :h FOR UPDATE"
        ),
        {"h": tokens.token_hash(token)},
    ).one_or_none()
    if row is None or row.used_at is not None or row.expires_at <= now_utc():
        raise AuthError("invite_invalid", "This invite link has expired or was already used.")
    passwords.check_policy(password, email=str(row.email))
    exists = conn.execute(
        text("SELECT 1 FROM users WHERE email = :e"), {"e": row.email}
    ).one_or_none()
    if exists:
        raise AuthError("user_exists", "Someone with that email already has an account.")
    user_id = conn.execute(
        text(
            "INSERT INTO users (tenant_id, email, full_name, role, password_hash) "
            "VALUES (:t, :e, :n, :r, :h) RETURNING id"
        ),
        {
            "t": tenant_id,
            "e": row.email,
            "n": full_name.strip()[:200],
            "r": row.role,
            "h": passwords.hash_password(password),
        },
    ).scalar_one()
    conn.execute(
        text("UPDATE invites SET used_at = :now WHERE token_hash = :h"),
        {"now": now_utc(), "h": tokens.token_hash(token)},
    )
    audit(
        conn,
        tenant_id,
        "invite_accepted",
        actor=user_id,
        entity="user",
        entity_id=str(user_id),
        ip=ip,
    )
    return user_id, Role(row.role)
