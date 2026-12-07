"""Builds the encryption objects from settings, and re-seals stored secrets after a rotation."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import Connection, text

from app.core.config import Settings
from app.core.crypto import Sealer
from app.core.keyring import TenantCipher
from app.core.logs import Redactor
from app.core.pqc import AuditSigner, KeyWrapper, LocalRootKey
from app.db.keystore import DbKeyStore


def build_cipher(settings: Settings) -> TenantCipher:
    # In production LocalRootKey is swapped for the cloud KMS adapter at go-live (Day 15).
    root = LocalRootKey(settings.data_key_bytes)
    return TenantCipher(
        KeyWrapper(root, settings.kem_seed_bytes), legacy=Sealer(settings.data_key_bytes)
    )


def build_log_redactor(settings: Settings) -> Redactor:
    """Masking for server logs. Its pseudonym key is derived from the root key, never equal."""
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"parttrail/log-pseudonyms"
    ).derive(settings.data_key_bytes)
    return Redactor(key)


class RealmIndex:
    """A keyed fingerprint of a QuickBooks company id (realmId).

    Intuit requires realmIds to be encrypted at rest, but webhooks and the one-company-one-account
    rule must still find a connection by realmId. The id itself is sealed like a token; this
    fingerprint is what gets looked up. Without the key, it cannot be reversed or guessed.
    """

    def __init__(self, key: bytes) -> None:
        self._key = key

    def digest(self, realm_id: str) -> bytes:
        return hmac.new(self._key, realm_id.encode(), hashlib.sha256).digest()


def build_realm_index(settings: Settings) -> RealmIndex:
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"parttrail/realm-index"
    ).derive(settings.data_key_bytes)
    return RealmIndex(key)


def build_audit_signer(settings: Settings) -> AuditSigner:
    return AuditSigner(settings.audit_signing_seed_bytes)


@dataclass(frozen=True)
class SealedColumn:
    """A column holding sealed secrets, and how to rebuild each row's sealing context."""

    table: str
    column: str
    key: str
    context: Callable[[UUID, str], str]


def totp_context(tenant_id: UUID, user_id: str) -> str:
    return f"users.totp:{tenant_id}:{user_id}"


def qbo_access_context(tenant_id: UUID, _key: str) -> str:
    return f"qbo.access:{tenant_id}"


def qbo_refresh_context(tenant_id: UUID, _key: str) -> str:
    return f"qbo.refresh:{tenant_id}"


def qbo_realm_context(tenant_id: UUID, _key: str) -> str:
    return f"qbo.realm:{tenant_id}"


def ai_key_context(tenant_id: UUID, _key: str) -> str:
    return f"ai.key:{tenant_id}"


def document_content_context(tenant_id: UUID, document_id: str) -> str:
    return f"documents.content:{tenant_id}:{document_id}"


def document_filename_context(tenant_id: UUID, document_id: str) -> str:
    return f"documents.filename:{tenant_id}:{document_id}"


def document_extracted_context(tenant_id: UUID, document_id: str) -> str:
    return f"documents.extracted:{tenant_id}:{document_id}"


def document_draft_context(tenant_id: UUID, document_id: str) -> str:
    return f"documents.draft:{tenant_id}:{document_id}"


# Every sealed column must be listed here so key rotation can re-seal it.
SEALED_COLUMNS: tuple[SealedColumn, ...] = (
    SealedColumn("users", "totp_secret_enc", "id", totp_context),
    SealedColumn("qbo_connections", "access_token_enc", "tenant_id", qbo_access_context),
    SealedColumn("qbo_connections", "refresh_token_enc", "tenant_id", qbo_refresh_context),
    SealedColumn("qbo_connections", "realm_id_enc", "tenant_id", qbo_realm_context),
    SealedColumn("ai_settings", "own_key_enc", "tenant_id", ai_key_context),
    SealedColumn("documents", "filename_enc", "id", document_filename_context),
    SealedColumn("documents", "content_enc", "id", document_content_context),
    SealedColumn("documents", "extracted_enc", "id", document_extracted_context),
    SealedColumn("documents", "draft_enc", "id", document_draft_context),
)


def reseal_tenant(conn: Connection, cipher: TenantCipher, tenant_id: UUID) -> int:
    """Re-seal every stored secret under the newest company key. Returns how many changed."""
    store = DbKeyStore(conn)
    changed = 0
    for col in SEALED_COLUMNS:
        # Keys first, then one value at a time: document files can be up to 15 MB each.
        keys = (
            conn.execute(
                text(
                    f"SELECT {col.key} FROM {col.table} "  # noqa: S608
                    f"WHERE {col.column} IS NOT NULL FOR UPDATE"
                )
            )
            .scalars()
            .all()
        )
        for key in keys:
            row = conn.execute(
                text(
                    f"SELECT {col.key} AS k, {col.column} AS v FROM {col.table} "  # noqa: S608
                    f"WHERE {col.key} = :k"
                ),
                {"k": key},
            ).one()
            sealed = bytes(row.v)
            if not cipher.needs_reseal(store, tenant_id, sealed):
                continue
            context = col.context(tenant_id, str(row.k))
            plain = cipher.open(store, tenant_id, sealed, context)
            conn.execute(
                text(f"UPDATE {col.table} SET {col.column} = :v WHERE {col.key} = :k"),  # noqa: S608
                {"v": cipher.seal(store, tenant_id, plain, context), "k": row.k},
            )
            changed += 1
    return changed
