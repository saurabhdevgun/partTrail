"""Company encryption keys and the tamper-evident audit log, on a real database."""

from __future__ import annotations

import threading
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app import audit
from app.cli import main as cli_main
from app.cli import provision_tenant
from app.core.config import Settings
from app.core.crypto import Sealer
from app.core.pqc import AuditSigner
from app.db.session import tenant_transaction
from app.security import build_audit_signer, totp_context

from .conftest import DB_URL
from .helpers import PASSWORD, Company, code, csrf, owner_with_2fa

pytestmark = pytest.mark.db


def stored_totp(engine: Engine, company: Company) -> bytes:
    with engine.connect() as conn:
        return bytes(
            conn.execute(
                text("SELECT totp_secret_enc FROM users WHERE email = :e"),
                {"e": company.owner_email},
            ).scalar_one()
        )


def sign_in_with_code(company: Company, secret: str, steps_ahead: int) -> int:
    c = company.client
    r = c.post("/api/auth/login", json={"email": company.owner_email, "password": PASSWORD})
    return c.post(
        "/api/auth/login/verify", json={"code": code(secret, steps_ahead)}, headers=csrf(r)
    ).status_code


def as_owner(engine: Engine, sql: str, **params: object) -> None:
    """Run SQL as the database owner with the append-only guard off: what an attacker with
    full database access could do."""
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only"))
        conn.execute(text(sql), params)
        conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only"))


def report_for(app: FastAPI, engine: Engine, company: Company) -> audit.AuditReport:
    verifier = app.state.audit_signer.verifier
    with tenant_transaction(engine, company.tenant_id) as conn:
        return audit.verify(conn, verifier, company.tenant_id)


def anchor_now(app: FastAPI, engine: Engine, company: Company) -> audit.Anchor | None:
    with tenant_transaction(engine, company.tenant_id) as conn:
        return audit.anchor(conn, app.state.audit_signer, company.tenant_id)


# ---------------------------------------------------------------------------------------------
# Company keys
# ---------------------------------------------------------------------------------------------


def test_2fa_secret_is_sealed_with_the_company_key(company: Company, engine: Engine) -> None:
    owner_with_2fa(company)
    sealed = stored_totp(engine, company)
    assert sealed[0] == 2  # company-key format
    assert int.from_bytes(sealed[1:5], "big") == 1  # key version 1
    with engine.connect() as conn:
        versions = (
            conn.execute(
                text("SELECT version FROM tenant_keys WHERE tenant_id = :t"),
                {"t": company.tenant_id},
            )
            .scalars()
            .all()
        )
    assert versions == [1]


def test_company_key_is_stored_wrapped(company: Company, engine: Engine) -> None:
    owner_with_2fa(company)
    with engine.connect() as conn:
        wrapped = bytes(
            conn.execute(
                text("SELECT wrapped_key FROM tenant_keys WHERE tenant_id = :t"),
                {"t": company.tenant_id},
            ).scalar_one()
        )
    assert len(wrapped) > 1088  # carries an ML-KEM-768 ciphertext


def test_day3_secret_moves_to_company_key_on_next_sign_in(
    app: FastAPI, company: Company, engine: Engine, settings: Settings
) -> None:
    owner = owner_with_2fa(company)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    with engine.connect() as conn:
        user_id = conn.execute(
            text("SELECT id FROM users WHERE email = :e"), {"e": company.owner_email}
        ).scalar_one()
    legacy = Sealer(settings.data_key_bytes).seal(
        owner.secret.encode(), totp_context(company.tenant_id, str(user_id))
    )
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE users SET totp_secret_enc = :s WHERE id = :u"), {"s": legacy, "u": user_id}
        )
    assert stored_totp(engine, company)[0] == 1
    assert sign_in_with_code(company, owner.secret, 1) == 200
    assert stored_totp(engine, company)[0] == 2


def test_key_rotation_reseals_and_sign_in_still_works(
    company: Company, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = owner_with_2fa(company)
    owner.client.post("/api/auth/logout", headers=owner.headers)
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    assert cli_main(["rotate-key", "--slug", company.slug]) == 0
    sealed = stored_totp(engine, company)
    assert int.from_bytes(sealed[1:5], "big") == 2
    assert sign_in_with_code(company, owner.secret, 1) == 200


def test_app_cannot_change_or_delete_company_keys(company: Company, engine: Engine) -> None:
    owner_with_2fa(company)
    for sql in ("UPDATE tenant_keys SET wrapped_key = '\\x00'", "DELETE FROM tenant_keys"):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            tenant_transaction(engine, company.tenant_id) as conn,
        ):
            conn.execute(text(sql))


def test_owner_cannot_change_company_keys_either(company: Company, engine: Engine) -> None:
    owner_with_2fa(company)
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(text("DELETE FROM tenant_keys WHERE tenant_id = :t"), {"t": company.tenant_id})


# ---------------------------------------------------------------------------------------------
# Audit hash chain
# ---------------------------------------------------------------------------------------------


def test_activity_produces_a_valid_numbered_chain(
    app: FastAPI, company: Company, engine: Engine
) -> None:
    owner_with_2fa(company)
    with engine.connect() as conn:
        seqs = (
            conn.execute(
                text("SELECT seq FROM audit_log WHERE tenant_id = :t ORDER BY seq"),
                {"t": company.tenant_id},
            )
            .scalars()
            .all()
        )
    assert seqs == list(range(1, len(seqs) + 1))
    report = report_for(app, engine, company)
    assert report.ok, report.problems
    assert report.entries_checked == len(seqs) >= 4


def test_edited_entry_is_detected(app: FastAPI, company: Company, engine: Engine) -> None:
    owner_with_2fa(company)
    as_owner(
        engine,
        "UPDATE audit_log SET action = 'nothing_to_see' WHERE tenant_id = :t AND seq = 2",
        t=company.tenant_id,
    )
    report = report_for(app, engine, company)
    assert "Entry 2 was changed after it was written." in report.problems


def test_deleted_entry_is_detected(app: FastAPI, company: Company, engine: Engine) -> None:
    owner_with_2fa(company)
    as_owner(engine, "DELETE FROM audit_log WHERE tenant_id = :t AND seq = 2", t=company.tenant_id)
    report = report_for(app, engine, company)
    assert not report.ok
    assert any("missing" in p for p in report.problems)


def test_signed_checkpoint_verifies(app: FastAPI, company: Company, engine: Engine) -> None:
    owner_with_2fa(company)
    made = anchor_now(app, engine, company)
    assert made is not None
    report = report_for(app, engine, company)
    assert report.ok, report.problems
    assert report.checkpoints_checked == 1


def test_full_rewrite_is_caught_by_the_signed_checkpoint(
    app: FastAPI, company: Company, engine: Engine
) -> None:
    owner_with_2fa(company)
    anchor_now(app, engine, company)
    # A careful attacker edits entry 2 and recomputes every hash after it, so the chain
    # alone looks perfect. Only the signed checkpoint can catch this.
    as_owner(
        engine,
        """
        DO $$
        DECLARE r record; prev bytea;
        BEGIN
            FOR r IN SELECT * FROM audit_log WHERE tenant_id = :'t' ORDER BY seq LOOP
                IF r.seq = 2 THEN r.action := 'nothing_to_see'; END IF;
                UPDATE audit_log
                SET action = r.action, prev_hash = prev,
                    hash = audit_digest(prev, r.seq, r.tenant_id, r.actor_user_id, r.action,
                                        r.entity, r.entity_id, r.occurred_at, r.ip, r.details)
                WHERE id = r.id
                RETURNING hash INTO prev;
            END LOOP;
        END $$
        """.replace(":'t'", f"'{company.tenant_id}'"),
    )
    report = report_for(app, engine, company)
    assert not any("was changed" in p for p in report.problems)  # the chain itself looks fine
    assert any("rewritten" in p for p in report.problems)


def test_cutting_entries_off_the_end_is_caught(
    app: FastAPI, company: Company, engine: Engine
) -> None:
    owner_with_2fa(company)
    made = anchor_now(app, engine, company)
    assert made is not None
    as_owner(
        engine,
        "DELETE FROM audit_log WHERE tenant_id = :t AND seq = :s",
        t=company.tenant_id,
        s=made.seq,
    )
    report = report_for(app, engine, company)
    assert any("no longer exists" in p for p in report.problems)


def test_checkpoint_signed_by_another_key_is_refused(
    app: FastAPI, company: Company, engine: Engine
) -> None:
    owner_with_2fa(company)
    forger = AuditSigner(bytes([9]) * 32)
    with tenant_transaction(engine, company.tenant_id) as conn:
        audit.anchor(conn, forger, company.tenant_id)
    report = report_for(app, engine, company)
    assert any("unknown key" in p for p in report.problems)


def test_checkpoint_with_bad_signature_is_refused(
    app: FastAPI, company: Company, engine: Engine
) -> None:
    owner_with_2fa(company)
    made = anchor_now(app, engine, company)
    assert made is not None
    verifier = app.state.audit_signer.verifier
    with tenant_transaction(engine, company.tenant_id) as conn:
        conn.execute(
            text(
                "INSERT INTO audit_anchors (tenant_id, seq, hash, key_id, sig_ml_dsa, sig_ed25519)"
                " VALUES (:t, :s, :h, :k, :m, :e)"
            ),
            {
                "t": company.tenant_id,
                "s": made.seq,
                "h": made.hash,
                "k": verifier.key_id,
                "m": b"\x00" * 3309,
                "e": b"\x00" * 64,
            },
        )
    report = report_for(app, engine, company)
    assert any("invalid signature" in p for p in report.problems)


def test_checkpoints_cannot_be_deleted(company: Company, engine: Engine, app: FastAPI) -> None:
    owner_with_2fa(company)
    anchor_now(app, engine, company)
    with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
        conn.execute(
            text("DELETE FROM audit_anchors WHERE tenant_id = :t"), {"t": company.tenant_id}
        )


def test_parallel_writers_never_clash(company: Company, engine: Engine) -> None:
    def write(n: int) -> None:
        for i in range(10):
            with tenant_transaction(engine, company.tenant_id) as conn:
                conn.execute(
                    text("INSERT INTO audit_log (tenant_id, action) VALUES (:t, :a)"),
                    {"t": company.tenant_id, "a": f"worker{n}.{i}"},
                )

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with engine.connect() as conn:
        seqs = (
            conn.execute(
                text("SELECT seq FROM audit_log WHERE tenant_id = :t ORDER BY seq"),
                {"t": company.tenant_id},
            )
            .scalars()
            .all()
        )
    assert seqs == list(range(1, len(seqs) + 1))


def test_each_company_has_its_own_chain(
    engine: Engine, settings: Settings, company: Company
) -> None:
    other = provision_tenant(
        engine, settings, f"chain-{uuid.uuid4().hex[:8]}", "Chain Co", "CA", "o@chain.example.com"
    )
    with engine.connect() as conn:
        first = conn.execute(
            text("SELECT min(seq), max(seq) FROM audit_log WHERE tenant_id = :t"),
            {"t": other.tenant_id},
        ).one()
    assert first == (1, 2)  # its own numbering starts at 1


# ---------------------------------------------------------------------------------------------
# Operator commands
# ---------------------------------------------------------------------------------------------


def test_cli_anchor_and_verify(
    company: Company,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner_with_2fa(company)
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    assert cli_main(["anchor-audit", "--slug", company.slug]) == 0
    assert cli_main(["verify-audit", "--slug", company.slug]) == 0
    out = capsys.readouterr().out
    assert f"{company.slug}: signed up to entry" in out
    assert f"{company.slug}: OK" in out
    as_owner(
        engine,
        "UPDATE audit_log SET action = 'x' WHERE tenant_id = :t AND seq = 1",
        t=company.tenant_id,
    )
    assert cli_main(["verify-audit", "--slug", company.slug]) == 1
    assert "PROBLEMS FOUND" in capsys.readouterr().out


def test_cli_anchors_every_company_when_no_slug_given(
    company: Company, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    owner_with_2fa(company)
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    assert cli_main(["anchor-audit"]) == 0
    assert f"{company.slug}: signed up to entry" in capsys.readouterr().out


def test_cli_unknown_company(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    with pytest.raises(SystemExit, match="No company"):
        cli_main(["verify-audit", "--slug", "no-such-company"])


def test_cli_generate_secrets_are_valid_settings(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["generate-secrets"]) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "=" in ln]
    env = dict(ln.split("=", 1) for ln in lines)
    settings = Settings.from_env(env)
    assert len(settings.data_key_bytes) == 32
    assert len(settings.kem_seed_bytes) == 64
    assert len(settings.audit_signing_seed_bytes) == 32


def test_cli_prints_public_keys(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["audit-public-key"]) == 0
    out = capsys.readouterr().out
    assert build_audit_signer(Settings()).verifier.key_id in out
    assert "ML-DSA-65" in out
