"""Post-quantum key wrapping and signing.

Key hierarchy (envelope encryption):

    root key (AES-256-GCM; a cloud KMS key in production)
      └─ wraps ─ ML-KEM-768 layer (NIST FIPS 203)
           └─ wraps ─ each company's data key (AES-256, one per key version)
                └─ seals ─ individual secrets (2FA seeds, QuickBooks tokens, ...)

Nothing in this chain relies on RSA or elliptic curves, which a large quantum computer could
break. AES-256 keeps about 128-bit strength against Grover's algorithm, and ML-KEM-768 is the
NIST post-quantum key-encapsulation standard. A data key opens only with BOTH the root key and
the ML-KEM private key, so a leak of one layer alone reveals nothing.

Audit checkpoints are signed twice: ML-DSA-65 (FIPS 204, post-quantum) and Ed25519 (classical,
widely audited). A checkpoint is valid only when both signatures verify.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa, mlkem
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

WRAP_VERSION = 1
KEM_CT_BYTES = 1088
NONCE_BYTES = 12
DEK_BYTES = 32


class KeyWrapError(Exception):
    """A wrapped key could not be opened: wrong keys, wrong company, or tampered."""


class RootKey(Protocol):
    """The outer layer. Locally an AES key from settings; in production a cloud KMS key."""

    def encrypt(self, plaintext: bytes, context: str) -> bytes: ...

    def decrypt(self, blob: bytes, context: str) -> bytes: ...


class LocalRootKey:
    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("root key must be 32 bytes")
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: bytes, context: str) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, plaintext, context.encode())

    def decrypt(self, blob: bytes, context: str) -> bytes:
        try:
            return self._aead.decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], context.encode())
        except (InvalidTag, ValueError) as exc:
            raise KeyWrapError("root layer failed authentication") from exc


def _context(tenant_id: UUID, version: int) -> str:
    return f"parttrail/tenant-dek/v{WRAP_VERSION}/{tenant_id}/{version}"


class KeyWrapper:
    """Wraps and unwraps company data keys with ML-KEM-768 inside the root key."""

    def __init__(self, root: RootKey, kem_seed: bytes) -> None:
        if len(kem_seed) != 64:
            raise ValueError("ML-KEM seed must be 64 bytes")
        self._root = root
        self._kem = mlkem.MLKEM768PrivateKey.from_seed_bytes(kem_seed)
        self._kem_public = self._kem.public_key()

    @staticmethod
    def _kek(shared_secret: bytes, context: str) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=context.encode()).derive(
            shared_secret
        )

    def new_data_key(self) -> bytes:
        return os.urandom(DEK_BYTES)

    def wrap(self, dek: bytes, tenant_id: UUID, version: int) -> bytes:
        if len(dek) != DEK_BYTES:
            raise ValueError("data key must be 32 bytes")
        context = _context(tenant_id, version)
        shared_secret, kem_ct = self._kem_public.encapsulate()
        nonce = os.urandom(NONCE_BYTES)
        inner = (
            kem_ct
            + nonce
            + AESGCM(self._kek(shared_secret, context)).encrypt(nonce, dek, context.encode())
        )
        return bytes([WRAP_VERSION]) + self._root.encrypt(inner, context)

    def unwrap(self, wrapped: bytes, tenant_id: UUID, version: int) -> bytes:
        if not wrapped or wrapped[0] != WRAP_VERSION:
            raise KeyWrapError("unknown wrapped-key format")
        context = _context(tenant_id, version)
        inner = self._root.decrypt(wrapped[1:], context)
        if len(inner) < KEM_CT_BYTES + NONCE_BYTES + DEK_BYTES + 16:
            raise KeyWrapError("wrapped key is damaged")
        kem_ct = inner[:KEM_CT_BYTES]
        nonce = inner[KEM_CT_BYTES : KEM_CT_BYTES + NONCE_BYTES]
        body = inner[KEM_CT_BYTES + NONCE_BYTES :]
        try:
            shared_secret = self._kem.decapsulate(kem_ct)
            return AESGCM(self._kek(shared_secret, context)).decrypt(nonce, body, context.encode())
        except (InvalidTag, ValueError) as exc:
            raise KeyWrapError("post-quantum layer failed authentication") from exc


# ---------------------------------------------------------------------------------------------
# Hybrid signatures for audit checkpoints
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class HybridSignature:
    ml_dsa: bytes
    ed25519: bytes


class AuditSigner:
    """Signs with ML-DSA-65 and Ed25519 keys derived from one 32-byte seed."""

    def __init__(self, seed: bytes) -> None:
        if len(seed) != 32:
            raise ValueError("signing seed must be 32 bytes")

        def derive(label: bytes) -> bytes:
            return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=label).derive(seed)

        self._ml_dsa = mldsa.MLDSA65PrivateKey.from_seed_bytes(derive(b"parttrail/audit/ml-dsa-65"))
        self._ed25519 = ed25519.Ed25519PrivateKey.from_private_bytes(
            derive(b"parttrail/audit/ed25519")
        )
        self.verifier = AuditVerifier(
            self._ml_dsa.public_key().public_bytes_raw(),
            self._ed25519.public_key().public_bytes_raw(),
        )

    def sign(self, message: bytes) -> HybridSignature:
        return HybridSignature(self._ml_dsa.sign(message), self._ed25519.sign(message))


class AuditVerifier:
    """Checks checkpoint signatures with public keys only. Safe to run anywhere."""

    def __init__(self, ml_dsa_public: bytes, ed25519_public: bytes) -> None:
        self.ml_dsa_public = ml_dsa_public
        self.ed25519_public = ed25519_public
        self._ml_dsa = mldsa.MLDSA65PublicKey.from_public_bytes(ml_dsa_public)
        self._ed25519 = ed25519.Ed25519PublicKey.from_public_bytes(ed25519_public)

    @property
    def key_id(self) -> str:
        return hashlib.sha256(self.ml_dsa_public + self.ed25519_public).hexdigest()[:16]

    def verify(self, message: bytes, signature: HybridSignature) -> bool:
        try:
            self._ml_dsa.verify(signature.ml_dsa, message)
            self._ed25519.verify(signature.ed25519, message)
        except InvalidSignature:
            return False
        return True
