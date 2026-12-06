"""Operator commands.

    python -m app.cli create-tenant --slug acme-trucks --name "Acme Trucks" \\
        --country CA --owner-email owner@acmetrucks.ca
    python -m app.cli generate-secrets          # fresh production keys, printed once
    python -m app.cli rotate-key --slug acme-trucks
    python -m app.cli anchor-audit [--slug acme-trucks]   # all companies when no slug
    python -m app.cli verify-audit --slug acme-trucks
    python -m app.cli audit-public-key           # give this to auditors

New companies are created by you (the operator) for now; self-serve sign-up comes later.
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
from dataclasses import dataclass
from uuid import UUID

import httpx
from sqlalchemy import Engine, text

from app import audit
from app.auth import service
from app.auth.permissions import Role
from app.core.config import Settings
from app.db.keystore import DbKeyStore
from app.db.session import make_engine, no_tenant_transaction, tenant_transaction
from app.quickbooks import importer, retention, sync
from app.quickbooks.oauth import IntuitOAuth
from app.security import build_audit_signer, build_cipher, reseal_tenant


@dataclass(frozen=True)
class ProvisionedTenant:
    tenant_id: UUID
    slug: str
    invite_token: str
    invite_url: str


def provision_tenant(
    engine: Engine, settings: Settings, slug: str, name: str, country: str, owner_email: str
) -> ProvisionedTenant:
    with no_tenant_transaction(engine) as conn:
        tenant_id = conn.execute(
            text("SELECT create_tenant(:s, :n, :c)"), {"s": slug, "n": name, "c": country}
        ).scalar_one()
    with tenant_transaction(engine, tenant_id) as conn:
        token, _ = service.create_invite(conn, tenant_id, owner_email, Role.OWNER, None)
        service.audit(conn, tenant_id, "tenant_created", details={"slug": slug.lower()})
    url = f"{settings.public_url(slug.lower())}/accept-invite#token={token}"
    return ProvisionedTenant(tenant_id, slug.lower(), token, url)


def _b64(n: int) -> str:
    return base64.urlsafe_b64encode(os.urandom(n)).decode()


def generate_secrets() -> str:
    """Fresh key material for a new environment, in .env format."""
    return "\n".join(
        [
            "# Store these in your secret manager. Losing PARTTRAIL_DATA_KEY or",
            "# PARTTRAIL_KEM_SEED makes encrypted data unreadable; keep an offline backup.",
            f"PARTTRAIL_DATA_KEY={_b64(32)}",
            f"PARTTRAIL_KEM_SEED={_b64(64)}",
            f"PARTTRAIL_AUDIT_SIGNING_SEED={_b64(32)}",
        ]
    )


def tenant_ids(engine: Engine, slug: str | None) -> list[tuple[UUID, str]]:
    with engine.begin() as conn:  # operator connection: lists every company
        if slug:
            rows = conn.execute(
                text("SELECT id, slug FROM tenants WHERE slug = :s"), {"s": slug.lower()}
            ).all()
            if not rows:
                raise SystemExit(f"No company with subdomain {slug!r}.")
        else:
            rows = conn.execute(
                text("SELECT id, slug FROM tenants WHERE status = 'active' ORDER BY slug")
            ).all()
    return [(r.id, r.slug) for r in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-tenant", help="create a company and invite its owner")
    create.add_argument("--slug", required=True, help="subdomain, e.g. acme-trucks")
    create.add_argument("--name", required=True)
    create.add_argument("--country", default="CA", choices=["CA", "US"])
    create.add_argument("--owner-email", required=True)
    sub.add_parser("generate-secrets", help="print fresh production keys")
    sub.add_parser("audit-public-key", help="print the audit checkpoint public keys")
    rotate = sub.add_parser("rotate-key", help="give a company a new data key and re-seal")
    rotate.add_argument("--slug", required=True)
    anchor = sub.add_parser("anchor-audit", help="sign the current end of the audit log")
    anchor.add_argument("--slug")
    check = sub.add_parser("verify-audit", help="check the audit log was not changed")
    check.add_argument("--slug", required=True)
    changes = sub.add_parser(
        "sync-changes", help="fetch what changed in QuickBooks (run every 15 minutes)"
    )
    changes.add_argument("--slug")
    sub.add_parser(
        "purge-disconnected",
        help="delete QuickBooks data of companies disconnected over 30 days ago (run daily)",
    )
    args = parser.parse_args(argv)

    if args.command == "generate-secrets":
        print(generate_secrets())
        return 0

    settings = Settings.from_env()
    if args.command == "audit-public-key":
        verifier = build_audit_signer(settings).verifier
        print(f"key id:      {verifier.key_id}")
        print(f"ML-DSA-65:   {base64.b64encode(verifier.ml_dsa_public).decode()}")
        print(f"Ed25519:     {base64.b64encode(verifier.ed25519_public).decode()}")
        return 0

    engine = make_engine(settings)
    try:
        return _run(args, settings, engine)
    finally:
        engine.dispose()


def _run(args: argparse.Namespace, settings: Settings, engine: Engine) -> int:
    if args.command == "create-tenant":
        result = provision_tenant(
            engine, settings, args.slug, args.name, args.country, args.owner_email
        )
        print(f"Created {args.name} at {settings.public_url(result.slug)}")
        print("Send this one-time link to the owner (valid 7 days):")
        print(result.invite_url)
        return 0

    if args.command == "rotate-key":
        cipher = build_cipher(settings)
        for tenant_id, slug in tenant_ids(engine, args.slug):
            with tenant_transaction(engine, tenant_id) as conn:
                version = cipher.rotate(DbKeyStore(conn), tenant_id)
                changed = reseal_tenant(conn, cipher, tenant_id)
                service.audit(conn, tenant_id, "data_key_rotated", details={"version": version})
            print(f"{slug}: now on key version {version}; re-sealed {changed} secrets.")
        return 0

    if args.command == "anchor-audit":
        signer = build_audit_signer(settings)
        for tenant_id, slug in tenant_ids(engine, args.slug):
            with tenant_transaction(engine, tenant_id) as conn:
                made = audit.anchor(conn, signer, tenant_id)
            print(f"{slug}: " + (f"signed up to entry {made.seq}." if made else "log is empty."))
        return 0

    if args.command == "sync-changes":
        return _sync_changes(settings, engine, args.slug)

    if args.command == "purge-disconnected":
        due = retention.due_for_purge(engine)
        for tenant_id, slug in due:
            with tenant_transaction(engine, tenant_id) as conn:
                counts = retention.purge(conn)
                service.audit(
                    conn,
                    tenant_id,
                    "quickbooks_data_deleted",
                    details={"reason": "retention_period_ended", **counts},
                )
            print(f"{slug}: deleted {sum(counts.values())} rows copied from QuickBooks.")
        if not due:
            print("Nothing to delete.")
        return 0

    # verify-audit
    verifier = build_audit_signer(settings).verifier
    failed = False
    for tenant_id, slug in tenant_ids(engine, args.slug):
        with tenant_transaction(engine, tenant_id) as conn:
            report = audit.verify(conn, verifier, tenant_id)
        status = "OK" if report.ok else "PROBLEMS FOUND"
        print(
            f"{slug}: {status} ({report.entries_checked} entries, "
            f"{report.checkpoints_checked} signed checkpoints)"
        )
        for problem in report.problems:
            print(f"  - {problem}")
        failed = failed or not report.ok
    return 1 if failed else 0


def make_http() -> httpx.Client:
    return httpx.Client(follow_redirects=False)


def _sync_changes(settings: Settings, engine: Engine, slug: str | None) -> int:
    if not settings.qbo_configured:
        print("QuickBooks keys are not set; nothing to sync.")
        return 1
    cipher = build_cipher(settings)
    failed = False
    with make_http() as http:
        oauth = IntuitOAuth(
            http,
            settings.qbo_client_id,
            settings.qbo_client_secret.get_secret_value(),
            settings.qbo_callback_url,
        )
        for tenant_id, tenant_slug in connected_tenants(engine, slug):
            try:
                client = importer.open_client(engine, cipher, oauth, http, tenant_id)
                result = sync.sync_changes(engine, tenant_id, client)
            except importer.ImportBusy:
                print(f"{tenant_slug}: an import or sync is running; skipped.")
                continue
            except Exception as exc:
                # Saved in sync_state for the settings page; one company never stops the rest.
                print(f"{tenant_slug}: failed ({type(exc).__name__}).")
                failed = True
                continue
            changed = sum(r.fetched for r in result.results)
            print(f"{tenant_slug}: {result.mode}, {changed} records.")
    return 1 if failed else 0


def connected_tenants(engine: Engine, slug: str | None) -> list[tuple[UUID, str]]:
    with engine.begin() as conn:  # operator connection: lists every company
        rows = conn.execute(
            text(
                "SELECT t.id, t.slug FROM qbo_connections c JOIN tenants t ON t.id = c.tenant_id "
                "WHERE c.status = 'connected' AND t.status = 'active' "
                "AND (CAST(:s AS text) IS NULL OR t.slug = lower(:s)) ORDER BY t.slug"
            ),
            {"s": slug},
        ).all()
    return [(row.id, row.slug) for row in rows]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
