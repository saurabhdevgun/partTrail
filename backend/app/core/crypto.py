"""Sealing small secrets at rest (2FA secrets, QuickBooks tokens) with AES-256-GCM.

Format: version byte (1) | 12-byte nonce | ciphertext+tag. The associated data binds a sealed
value to where it belongs (for example "users.totp:<tenant>:<user>"), so a value copied into
another row or tenant fails to open.

Day 4 replaces the single key with per-tenant data keys wrapped by ML-KEM-768 and a KMS key;
the version byte lets old values be read and re-sealed.
"""

from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
NONCE_BYTES = 12
KEY_BYTES = 32


class SealError(Exception):
    """A sealed value could not be opened: wrong key, wrong context, or tampered."""


class Sealer:
    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise ValueError("key must be 32 bytes")
        self._aead = AESGCM(key)

    def seal(self, plaintext: bytes, context: str) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return bytes([VERSION]) + nonce + self._aead.encrypt(nonce, plaintext, context.encode())

    def open(self, sealed: bytes, context: str) -> bytes:
        if len(sealed) < 1 + NONCE_BYTES + 16 or sealed[0] != VERSION:
            raise SealError("unknown or damaged sealed value")
        nonce, body = sealed[1 : 1 + NONCE_BYTES], sealed[1 + NONCE_BYTES :]
        try:
            return self._aead.decrypt(nonce, body, context.encode())
        except InvalidTag as exc:
            raise SealError("sealed value failed authentication") from exc
