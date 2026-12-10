"""Operator commands.

    python -m app.cli migrate                   # platform, template, then every company
    python -m app.cli download-model --to DIR   # the local embedding model (build time)
    python -m app.cli load-question-examples    # refresh the question filter's examples
    python -m app.cli create-company --slug acme-trucks --name "Acme Trucks" \\
        --country CA --owner-email owner@acmetrucks.ca [--feature early_updates]
    python -m app.cli generate-secrets          # fresh production keys, printed once
    python -m app.cli rotate-key --slug acme-trucks
    python -m app.cli anchor-audit [--slug acme-trucks]   # all companies when no slug
    python -m app.cli verify-audit --slug acme-trucks
    python -m app.cli audit-public-key           # give this to auditors
    python -m app.cli reset-2fa --slug acme-trucks --email owner@acmetrucks.ca

New companies are created by you (the operator) for now; self-serve sign-up comes later.
Each company gets its own database (app/provisioning.py); commands that work on every company
go through them one at a time, and one company's failure never stops the rest.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import Engine, create_engine, pool, text

from app import audit, provisioning
from app.ai import embeddings, question_filter
from app.ai.tracing import make_provider
from app.auth import service
from app.companies import Company, CompanyDatabases, Directory, admin_url
from app.core.config import Settings
from app.db.keystore import DbKeyStore
from app.db.session import make_engine, tenant_transaction
from app.documents import verify
from app.evals import live
from app.quickbooks import importer, retention, sync
from app.quickbooks.oauth import IntuitOAuth
from app.security import build_audit_signer, build_cipher, reseal_tenant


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
            "# Company database passwords are derived from this; changing it means resetting",
            "# every company login (python -m app.cli reset-logins).",
            f"PARTTRAIL_DB_LOGIN_KEY={_b64(32)}",
        ]
    )


@dataclass(frozen=True)
class Target:
    company: Company
    engine: Engine


def targets(directory: Directory, databases: CompanyDatabases, slug: str | None) -> list[Target]:
    found = directory.companies(slug)
    if slug and not found:
        raise SystemExit(f"No company with subdomain {slug!r}.")
    return [Target(c, databases.engine(c)) for c in found]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="update the platform, the template and every company")
    sub.add_parser("reset-logins", help="re-derive every company login after a key change")
    model = sub.add_parser("download-model", help="fetch and check the local embedding model")
    model.add_argument("--to", required=True, help="folder for the model files")
    sub.add_parser("load-question-examples", help="embed and store the question filter's examples")
    create = sub.add_parser(
        "create-company", help="create a company with its own database and invite its owner"
    )
    create.add_argument("--slug", required=True, help="subdomain, e.g. acme-trucks")
    create.add_argument("--name", required=True)
    create.add_argument("--country", default="CA", choices=["CA", "US"])
    create.add_argument("--owner-email", required=True)
    create.add_argument("--feature", action="append", default=[], help="switch a feature on")
    sub.add_parser("generate-secrets", help="print fresh production keys")
    reset = sub.add_parser(
        "reset-2fa",
        help="turn off someone's 2-step sign-in after they lost their phone (check who asks!)",
    )
    reset.add_argument("--slug", required=True)
    reset.add_argument("--email", required=True)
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
    sub.add_parser(
        "platform-login",
        help="create the web app's own database login and print its PARTTRAIL_DATABASE_URL",
    )
    sub.add_parser(
        "check-database",
        help="rehearse creating and removing a company on the real database server",
    )
    ev = sub.add_parser(
        "eval",
        help="score the assistant and document reading with a real AI model (costs cents)",
    )
    ev.add_argument(
        "--provider", choices=["anthropic", "openai", "google", "xai"], default="anthropic"
    )
    ev.add_argument("--model", required=True, help="e.g. claude-sonnet-5-5")
    ev.add_argument("--out", default="eval-report", help="folder for report.md and report.json")
    ev.add_argument("--no-filter", action="store_true", help="skip the local question filter")
    args = parser.parse_args(argv)

    if args.command == "generate-secrets":
        print(generate_secrets())
        return 0

    if args.command == "download-model":
        with make_http() as http:
            fetched = embeddings.download(Path(args.to), http)
        print(f"Model ready in {args.to} ({', '.join(fetched) or 'already there'}).")
        return 0

    settings = Settings.from_env()
    if args.command == "audit-public-key":
        verifier = build_audit_signer(settings).verifier
        print(f"key id:      {verifier.key_id}")
        print(f"ML-DSA-65:   {base64.b64encode(verifier.ml_dsa_public).decode()}")
        print(f"Ed25519:     {base64.b64encode(verifier.ed25519_public).decode()}")
        return 0

    if args.command == "eval":
        return _eval(args, settings)
    if args.command == "platform-login":
        # A secret, printed for you to paste into the web app's settings; nothing stores it.
        print(provisioning.platform_login(settings).render_as_string(hide_password=False))
        return 0
    if args.command == "check-database":
        checks = provisioning.rehearse(settings)
        for c in checks:
            print(
                ("✓ " if c.problem is None else "✗ ")
                + c.step
                + (f": {c.problem}" if c.problem else "")
            )
        return 1 if any(c.problem for c in checks) else 0

    platform = make_engine(settings)
    databases = CompanyDatabases(settings)  # a sync holds its lock on one connection
    try:
        return _run(args, settings, Directory(platform), databases)
    finally:
        databases.dispose_all()
        platform.dispose()


def _eval(args: argparse.Namespace, settings: Settings) -> int:
    """A live eval run; exits 1 when a pass mark is missed. See docs/evals.md."""
    filter_ = None
    platform = None
    if settings.embedding_model_dir and not args.no_filter:
        platform = make_engine(settings)
        filter_ = question_filter.QuestionFilter(
            platform, embeddings.MiniLM(Path(settings.embedding_model_dir))
        )
    tracing = make_provider(settings.phoenix_endpoint)
    try:
        with httpx.Client(follow_redirects=False, timeout=120) as http:
            report = live.run(
                settings,
                live.Choice(args.provider, args.model),
                http,
                question_filter=filter_,
                tracer=tracing.get_tracer("parttrail.evals") if tracing else None,
            )
    finally:
        if tracing is not None:
            tracing.shutdown()
        if platform is not None:
            platform.dispose()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report.as_dict(), indent=2, default=str))
    (out / "report.md").write_text(report.markdown())
    print(report.markdown())
    return 1 if report.failed_gates() else 0


def _run(
    args: argparse.Namespace,
    settings: Settings,
    directory: Directory,
    databases: CompanyDatabases,
) -> int:
    if args.command == "migrate":
        # The platform first: on a new database the companies list doesn't exist until it has run.
        provisioning.migrate_database(admin_url(settings), section="platform")
        migrated = provisioning.migrate_all(settings, directory.companies(include_suspended=True))
        for slug in migrated.updated:
            print(f"{slug}: up to date.")
        if migrated.failed:
            print(f"{migrated.failed}: FAILED. Later companies were not updated.")
            return 1
        return _load_examples(settings)

    if args.command == "load-question-examples":
        return _load_examples(settings)

    if args.command == "reset-logins":
        for company in directory.companies(include_suspended=True):
            provisioning.reset_login(settings, company)
            print(f"{company.slug}: login reset.")
        return 0

    if args.command == "create-company":
        try:
            result = provisioning.create_company(
                settings,
                args.slug,
                args.name,
                args.country,
                args.owner_email,
                frozenset(args.feature),
            )
        except provisioning.ProvisioningError as exc:
            print(exc)
            return 1
        print(f"Created {args.name} at {settings.public_url(result.company.slug)}")
        print("Send this one-time link to the owner (valid 7 days):")
        print(result.invite_url)
        return 0

    if args.command == "reset-2fa":
        return _reset_2fa(targets(directory, databases, args.slug)[0], args.email)

    if args.command == "rotate-key":
        cipher = build_cipher(settings)
        for t in targets(directory, databases, args.slug):
            tenant_id, slug = t.company.id, t.company.slug
            with tenant_transaction(t.engine, tenant_id) as conn:
                version = cipher.rotate(DbKeyStore(conn), tenant_id)
                changed = reseal_tenant(conn, cipher, tenant_id)
                service.audit(conn, tenant_id, "data_key_rotated", details={"version": version})
            print(f"{slug}: now on key version {version}; re-sealed {changed} secrets.")
        return 0

    if args.command == "anchor-audit":
        signer = build_audit_signer(settings)
        for t in targets(directory, databases, args.slug):
            tenant_id, slug = t.company.id, t.company.slug
            with tenant_transaction(t.engine, tenant_id) as conn:
                made = audit.anchor(conn, signer, tenant_id)
            print(f"{slug}: " + (f"signed up to entry {made.seq}." if made else "log is empty."))
        return 0

    if args.command == "sync-changes":
        return _sync_changes(settings, targets(directory, databases, args.slug))

    if args.command == "purge-disconnected":
        due = [
            t
            for t in targets(directory, databases, None)
            if retention.due_for_purge(t.engine, t.company.id)
        ]
        for t in due:
            with tenant_transaction(t.engine, t.company.id) as conn:
                counts = retention.purge(conn)
                service.audit(
                    conn,
                    t.company.id,
                    "quickbooks_data_deleted",
                    details={"reason": "retention_period_ended", **counts},
                )
            directory.release_realm(t.company.id)
            print(f"{t.company.slug}: deleted {sum(counts.values())} rows copied from QuickBooks.")
        if not due:
            print("Nothing to delete.")
        return 0

    # verify-audit
    verifier = build_audit_signer(settings).verifier
    failed = False
    for t in targets(directory, databases, args.slug):
        tenant_id, slug = t.company.id, t.company.slug
        with tenant_transaction(t.engine, tenant_id) as conn:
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


def _reset_2fa(t: Target, email: str) -> int:
    """For an owner locked out with no recovery codes, once you've confirmed it's really them
    (a call to the number on file, not just an email). Owners and managers reset their team
    themselves from Settings."""
    with tenant_transaction(t.engine, t.company.id) as conn:
        user_id = conn.execute(
            text("SELECT id FROM users WHERE email = :e"), {"e": email}
        ).scalar_one_or_none()
        if user_id is not None:
            service.reset_totp(conn, t.company.id, user_id, actor=None)
    if user_id is None:
        print(f"{t.company.slug}: nobody with the email {email}.")
        return 1
    print(
        f"{t.company.slug}: 2-step sign-in reset for {email}. They're signed out everywhere "
        "and set up a new authenticator app at their next sign-in."
    )
    return 0


def _load_examples(settings: Settings) -> int:
    if not settings.embedding_model_dir:
        print("No embedding model set (PARTTRAIL_EMBEDDING_MODEL_DIR): question filter off.")
        return 0
    admin = make_engine_for(settings.admin_url)
    try:
        count = question_filter.load_examples(
            admin, embeddings.MiniLM(Path(settings.embedding_model_dir))
        )
    finally:
        admin.dispose()
    print(f"Question filter: {count} example questions loaded.")
    return 0


def make_engine_for(url: str) -> Engine:
    return create_engine(url, poolclass=pool.NullPool)


def make_http() -> httpx.Client:
    return httpx.Client(follow_redirects=False)


def _sync_changes(settings: Settings, companies: list[Target]) -> int:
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
        for t in [t for t in companies if connected(t.engine, t.company.id)]:
            engine, tenant_id, tenant_slug = t.engine, t.company.id, t.company.slug
            try:
                client = importer.open_client(engine, cipher, oauth, http, tenant_id)
                result = sync.sync_changes(engine, tenant_id, client)
                checked = verify.recheck_all(engine, client, tenant_id)
            except importer.ImportBusy:
                print(f"{tenant_slug}: an import or sync is running; skipped.")
                continue
            except Exception as exc:
                # Saved in sync_state for the settings page; one company never stops the rest.
                print(f"{tenant_slug}: failed ({type(exc).__name__}).")
                failed = True
                continue
            changed = sum(r.fetched for r in result.results)
            confirmed = f", {checked} earlier post(s) confirmed" if checked else ""
            print(f"{tenant_slug}: {result.mode}, {changed} records{confirmed}.")
    return 1 if failed else 0


def connected(engine: Engine, tenant_id: UUID) -> bool:
    with tenant_transaction(engine, tenant_id) as conn:
        return bool(
            conn.execute(
                text("SELECT EXISTS (SELECT 1 FROM qbo_connections WHERE status = 'connected')")
            ).scalar_one()
        )


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
