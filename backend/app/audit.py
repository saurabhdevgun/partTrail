"""Checking the audit log has not been changed, and signing checkpoints of it."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import Connection, text

from app.core.pqc import AuditSigner, AuditVerifier, HybridSignature

ANCHOR_PREFIX = b"parttrail-audit-anchor/v1"


def anchor_message(tenant_id: UUID, seq: int, chain_hash: bytes) -> bytes:
    return b"|".join(
        [ANCHOR_PREFIX, str(tenant_id).encode(), str(seq).encode(), chain_hash.hex().encode()]
    )


@dataclass(frozen=True)
class Anchor:
    seq: int
    hash: bytes


def anchor(conn: Connection, signer: AuditSigner, tenant_id: UUID) -> Anchor | None:
    """Sign the newest entry of this company's audit chain. None if the log is empty."""
    head = conn.execute(
        text("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1")
    ).one_or_none()
    if head is None:
        return None
    chain_hash = bytes(head.hash)
    sig = signer.sign(anchor_message(tenant_id, head.seq, chain_hash))
    conn.execute(
        text(
            "INSERT INTO audit_anchors (tenant_id, seq, hash, key_id, sig_ml_dsa, sig_ed25519) "
            "VALUES (:t, :s, :h, :k, :m, :e)"
        ),
        {
            "t": tenant_id,
            "s": head.seq,
            "h": chain_hash,
            "k": signer.verifier.key_id,
            "m": sig.ml_dsa,
            "e": sig.ed25519,
        },
    )
    return Anchor(head.seq, chain_hash)


@dataclass
class AuditReport:
    entries_checked: int = 0
    checkpoints_checked: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def verify(conn: Connection, verifier: AuditVerifier, tenant_id: UUID) -> AuditReport:
    report = AuditReport()
    rows = conn.execute(
        text(
            "SELECT seq, prev_hash, hash, audit_digest(prev_hash, seq, tenant_id, actor_user_id, "
            "action, entity, entity_id, occurred_at, ip, details) AS recomputed "
            "FROM audit_log ORDER BY seq"
        )
    ).all()
    hashes: dict[int, bytes] = {}
    expected_seq, prev = 1, None
    for row in rows:
        report.entries_checked += 1
        if row.seq != expected_seq:
            report.problems.append(f"Entries {expected_seq} to {row.seq - 1} are missing.")
        stored_prev = None if row.prev_hash is None else bytes(row.prev_hash)
        if stored_prev != prev:
            report.problems.append(f"Entry {row.seq} does not follow the entry before it.")
        if bytes(row.hash) != bytes(row.recomputed):
            report.problems.append(f"Entry {row.seq} was changed after it was written.")
        prev = bytes(row.hash)
        hashes[row.seq] = prev
        expected_seq = row.seq + 1

    anchors = conn.execute(
        text("SELECT seq, hash, key_id, sig_ml_dsa, sig_ed25519 FROM audit_anchors ORDER BY seq")
    ).all()
    for a in anchors:
        report.checkpoints_checked += 1
        chain_hash = bytes(a.hash)
        if a.key_id != verifier.key_id:
            report.problems.append(f"Checkpoint at entry {a.seq} was signed by an unknown key.")
            continue
        signature = HybridSignature(bytes(a.sig_ml_dsa), bytes(a.sig_ed25519))
        if not verifier.verify(anchor_message(tenant_id, a.seq, chain_hash), signature):
            report.problems.append(f"Checkpoint at entry {a.seq} has an invalid signature.")
        elif a.seq not in hashes:
            report.problems.append(
                f"Checkpoint at entry {a.seq} points at an entry that no longer exists."
            )
        elif hashes[a.seq] != chain_hash:
            report.problems.append(
                f"The log was rewritten: entry {a.seq} no longer matches its signed checkpoint."
            )
    return report
