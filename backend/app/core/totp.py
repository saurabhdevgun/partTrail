"""Time-based one-time codes (RFC 6238), the 6-digit codes from authenticator apps."""

from __future__ import annotations

import base64
import hmac
import os
import struct
import time
from urllib.parse import quote, urlencode

STEP_SECONDS = 30
DIGITS = 6
SECRET_BYTES = 20  # 160 bits, as RFC 4226 recommends


def new_secret() -> str:
    """A fresh secret in base32, the form authenticator apps accept."""
    return base64.b32encode(os.urandom(SECRET_BYTES)).decode().rstrip("=")


def _decode(secret: str) -> bytes:
    cleaned = secret.replace(" ", "").upper()
    return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))


def time_step(at: float | None = None) -> int:
    return int((time.time() if at is None else at) // STEP_SECONDS)


def code_at_step(secret: str, step: int, digits: int = DIGITS, digest: str = "sha1") -> str:
    mac = hmac.new(_decode(secret), struct.pack(">Q", step), digest).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def verify(
    secret: str, code: str, *, at: float | None = None, last_used_step: int | None = None
) -> int | None:
    """Check a code, allowing one step of clock drift either way.

    Returns the matched time step (store it to block reuse of the same code), or None.
    A code at or before last_used_step is refused, so a stolen code cannot be replayed.
    """
    code = code.strip().replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    now = time_step(at)
    for step in (now - 1, now, now + 1):
        if last_used_step is not None and step <= last_used_step:
            continue
        if hmac.compare_digest(code_at_step(secret, step), code):
            return step
    return None


def provisioning_uri(secret: str, account: str, issuer: str = "PartTrail") -> str:
    """The otpauth:// link shown as a QR code for authenticator apps."""
    label = quote(f"{issuer}:{account}")
    query = urlencode(
        {"secret": secret, "issuer": issuer, "digits": DIGITS, "period": STEP_SECONDS}
    )
    return f"otpauth://totp/{label}?{query}"
