"""Per-company data keys and sealing secrets with them.

Sealed value format (version 2):
    0x02 | key version (4 bytes, big-endian) | 12-byte nonce | AES-256-GCM ciphertext + tag

Version 1 values (sealed with the single root key on Day 3) still open, and needs_reseal()
reports them so they are rewritten under the company key the next time they are used.
"""

from __future__ import annotations

import os
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.crypto import Sealer, SealError
from app.core.pqc import KeyWrapper

SEAL_V2 = 2
HEADER = struct.Struct(">BI")  # format byte, key version
NONCE_BYTES = 12
CACHE_SECONDS = 300


class KeyStore(Protocol):
    """Where wrapped company keys live. The database in the app; a dict in unit tests."""

    def latest(self, tenant_id: UUID) -> tuple[int, bytes] | None: ...

    def get(self, tenant_id: UUID, version: int) -> bytes | None: ...

    def add(self, tenant_id: UUID, version: int, wrapped: bytes) -> bool:
        """Store a new version. Returns False if that version already exists."""
        ...


@dataclass
class MemoryKeyStore:
    keys: dict[tuple[UUID, int], bytes] = field(default_factory=dict)

    def latest(self, tenant_id: UUID) -> tuple[int, bytes] | None:
        versions = [v for (t, v) in self.keys if t == tenant_id]
        if not versions:
            return None
        top = max(versions)
        return top, self.keys[(tenant_id, top)]

    def get(self, tenant_id: UUID, version: int) -> bytes | None:
        return self.keys.get((tenant_id, version))

    def add(self, tenant_id: UUID, version: int, wrapped: bytes) -> bool:
        if (tenant_id, version) in self.keys:
            return False
        self.keys[(tenant_id, version)] = wrapped
        return True


class TenantCipher:
    def __init__(self, wrapper: KeyWrapper, legacy: Sealer, cache_seconds: int = CACHE_SECONDS):
        self._wrapper = wrapper
        self._legacy = legacy
        self._cache_seconds = cache_seconds
        self._cache: dict[tuple[UUID, int], tuple[bytes, float]] = {}
        self._lock = threading.Lock()

    # -- keys ----------------------------------------------------------------------------------

    def _cached(self, tenant_id: UUID, version: int) -> bytes | None:
        with self._lock:
            hit = self._cache.get((tenant_id, version))
            if hit and hit[1] > time.monotonic():
                return hit[0]
            self._cache.pop((tenant_id, version), None)
            return None

    def _remember(self, tenant_id: UUID, version: int, dek: bytes) -> None:
        with self._lock:
            self._cache[(tenant_id, version)] = (dek, time.monotonic() + self._cache_seconds)

    def forget(self) -> None:
        with self._lock:
            self._cache.clear()

    def _key(self, store: KeyStore, tenant_id: UUID, version: int) -> bytes:
        dek = self._cached(tenant_id, version)
        if dek is None:
            wrapped = store.get(tenant_id, version)
            if wrapped is None:
                raise SealError(f"company key version {version} not found")
            dek = self._wrapper.unwrap(wrapped, tenant_id, version)
            self._remember(tenant_id, version, dek)
        return dek

    def current_key(self, store: KeyStore, tenant_id: UUID) -> tuple[int, bytes]:
        """The newest key version, creating version 1 the first time a company needs one."""
        found = store.latest(tenant_id)
        if found is None:
            self.rotate(store, tenant_id)
            found = store.latest(tenant_id)
            if found is None:
                raise SealError("could not create a company key")
        version, _ = found
        return version, self._key(store, tenant_id, version)

    def rotate(self, store: KeyStore, tenant_id: UUID) -> int:
        """Add a new key version. New values use it; old values stay readable until resealed."""
        found = store.latest(tenant_id)
        version = 1 if found is None else found[0] + 1
        dek = self._wrapper.new_data_key()
        if store.add(tenant_id, version, self._wrapper.wrap(dek, tenant_id, version)):
            self._remember(tenant_id, version, dek)
        return version

    # -- values --------------------------------------------------------------------------------

    def seal(self, store: KeyStore, tenant_id: UUID, plaintext: bytes, context: str) -> bytes:
        version, dek = self.current_key(store, tenant_id)
        nonce = os.urandom(NONCE_BYTES)
        header = HEADER.pack(SEAL_V2, version)
        aad = header + _aad(tenant_id, context)
        return header + nonce + AESGCM(dek).encrypt(nonce, plaintext, aad)

    def open(self, store: KeyStore, tenant_id: UUID, sealed: bytes, context: str) -> bytes:
        if not sealed:
            raise SealError("empty sealed value")
        if sealed[0] == 1:
            return self._legacy.open(sealed, context)
        if sealed[0] != SEAL_V2 or len(sealed) < HEADER.size + NONCE_BYTES + 16:
            raise SealError("unknown or damaged sealed value")
        header = sealed[: HEADER.size]
        _, version = HEADER.unpack(header)
        nonce = sealed[HEADER.size : HEADER.size + NONCE_BYTES]
        body = sealed[HEADER.size + NONCE_BYTES :]
        dek = self._key(store, tenant_id, version)
        try:
            return AESGCM(dek).decrypt(nonce, body, header + _aad(tenant_id, context))
        except InvalidTag as exc:
            raise SealError("sealed value failed authentication") from exc

    def needs_reseal(self, store: KeyStore, tenant_id: UUID, sealed: bytes) -> bool:
        """True for Day 3 values and for values sealed under an older key version."""
        if not sealed or sealed[0] != SEAL_V2:
            return True
        _, version = HEADER.unpack(sealed[: HEADER.size])
        latest = store.latest(tenant_id)
        return latest is not None and version < latest[0]


def _aad(tenant_id: UUID, context: str) -> bytes:
    return f"{tenant_id}|{context}".encode()
