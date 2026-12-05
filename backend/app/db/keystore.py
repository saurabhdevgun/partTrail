"""Company keys stored in the tenant_keys table (inside a tenant_transaction)."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import Connection, text


class DbKeyStore:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def latest(self, tenant_id: UUID) -> tuple[int, bytes] | None:
        row = self.conn.execute(
            text(
                "SELECT version, wrapped_key FROM tenant_keys WHERE tenant_id = :t "
                "ORDER BY version DESC LIMIT 1"
            ),
            {"t": tenant_id},
        ).one_or_none()
        return None if row is None else (row.version, bytes(row.wrapped_key))

    def get(self, tenant_id: UUID, version: int) -> bytes | None:
        wrapped = self.conn.execute(
            text("SELECT wrapped_key FROM tenant_keys WHERE tenant_id = :t AND version = :v"),
            {"t": tenant_id, "v": version},
        ).scalar_one_or_none()
        return None if wrapped is None else bytes(wrapped)

    def add(self, tenant_id: UUID, version: int, wrapped: bytes) -> bool:
        inserted = self.conn.execute(
            text(
                "INSERT INTO tenant_keys (tenant_id, version, wrapped_key) VALUES (:t, :v, :w) "
                "ON CONFLICT (tenant_id, version) DO NOTHING RETURNING version"
            ),
            {"t": tenant_id, "v": version, "w": wrapped},
        ).scalar_one_or_none()
        return inserted is not None
