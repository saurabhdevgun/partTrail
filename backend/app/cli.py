"""Admin commands.

    python -m app.cli create-tenant --slug acme-trucks --name "Acme Trucks" \\
        --country CA --owner-email owner@acmetrucks.ca

Creates the company and prints a one-time link for the owner to set a password.
New companies are created by you (the operator) for now; self-serve sign-up comes later.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Engine, text

from app.auth import service
from app.auth.permissions import Role
from app.core.config import Settings
from app.db.session import make_engine, no_tenant_transaction, tenant_transaction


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-tenant", help="create a company and invite its owner")
    create.add_argument("--slug", required=True, help="subdomain, e.g. acme-trucks")
    create.add_argument("--name", required=True)
    create.add_argument("--country", default="CA", choices=["CA", "US"])
    create.add_argument("--owner-email", required=True)
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    engine = make_engine(settings)
    try:
        result = provision_tenant(
            engine, settings, args.slug, args.name, args.country, args.owner_email
        )
    finally:
        engine.dispose()
    print(f"Created {args.name} at {settings.public_url(result.slug)}")
    print("Send this one-time link to the owner (valid 7 days):")
    print(result.invite_url)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
