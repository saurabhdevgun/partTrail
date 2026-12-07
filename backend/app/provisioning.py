"""Operator work on company databases: create a company, update every schema, remove one.

These run with the admin login (settings.admin_url), from the command line or a deploy step,
never inside the web app, which has no right to create databases or roles.

A new company gets:
  * a login and a database both named ptc_<16 hex>, the login's password derived from
    PARTTRAIL_DB_LOGIN_KEY (see app.companies.login_password);
  * CONNECT on its own database only: PUBLIC's default CONNECT is revoked, so no other
    company's login (and not the platform login) can open it;
  * membership of the shared group roles parttrail_app and parttrail_ai_reader, which hold the
    table grants inside each company database;
  * the latest schema, copied from the template database when there is one;
  * its row in the platform directory, written last, so a half-made company is never served.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError

from app.auth import service
from app.auth.permissions import Role
from app.companies import Company, admin_url, company_url, login_password
from app.core.config import Settings
from app.db.session import no_tenant_transaction, tenant_transaction
from app.tenancy import SLUG_RE

BACKEND = Path(__file__).resolve().parents[1]
RESERVED = frozenset(
    [
        "www",
        "api",
        "app",
        "admin",
        "mail",
        "status",
        "docs",
        "help",
        "support",
        "billing",
        "login",
        "auth",
        "static",
        "assets",
    ]
)

_GROUP_ROLES = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'parttrail_app') THEN
        CREATE ROLE parttrail_app NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'parttrail_ai_reader') THEN
        CREATE ROLE parttrail_ai_reader NOLOGIN;
    END IF;
END
$$
"""


class ProvisioningError(Exception):
    pass


@dataclass(frozen=True)
class NewCompany:
    company: Company
    invite_token: str
    invite_url: str


def _admin(url: URL) -> Engine:
    # CREATE/DROP DATABASE can't run inside a transaction block.
    return create_engine(url, isolation_level="AUTOCOMMIT", poolclass=pool.NullPool)


def _quote_ident(name: str) -> str:
    if not name.replace("_", "").isalnum() or name != name.lower():
        raise ValueError(f"unsafe identifier: {name!r}")
    return f'"{name}"'


def migrate_database(url: URL | str, revision: str = "head", section: str = "alembic") -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND / "alembic.ini"), ini_section=section)
    cfg.attributes["database_url"] = (
        url.render_as_string(hide_password=False) if isinstance(url, URL) else url
    )
    command.upgrade(cfg, revision)


def database_exists(settings: Settings, name: str, db_host: str | None = None) -> bool:
    engine = _admin(admin_url(settings, db_host=db_host))
    try:
        with engine.connect() as conn:
            return bool(
                conn.execute(
                    text("SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = :n)"),
                    {"n": name},
                ).scalar_one()
            )
    finally:
        engine.dispose()


def ensure_template(settings: Settings) -> bool:
    """Create the template database if missing and bring it to the latest schema.
    Returns False when no template is configured."""
    name = settings.company_template_db
    if not name:
        return False
    if not database_exists(settings, name):
        engine = _admin(admin_url(settings))
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql(_GROUP_ROLES)
                conn.exec_driver_sql(f"CREATE DATABASE {_quote_ident(name)}")
                # Only the admin login may open it; it is copied, never served.
                conn.exec_driver_sql(f"REVOKE CONNECT ON DATABASE {_quote_ident(name)} FROM PUBLIC")
        finally:
            engine.dispose()
    migrate_database(admin_url(settings, name))
    return True


def create_company(
    settings: Settings,
    slug: str,
    name: str,
    country: str,
    owner_email: str,
    features: frozenset[str] = frozenset(),
) -> NewCompany:
    slug = slug.strip().lower()
    if not SLUG_RE.match(slug) or slug in RESERVED:
        raise ProvisioningError(f"{slug!r} can't be used as a subdomain.")
    platform = create_engine(admin_url(settings), poolclass=pool.NullPool)
    try:
        with platform.connect() as conn:
            taken = conn.execute(
                text("SELECT EXISTS (SELECT 1 FROM companies WHERE slug = :s)"), {"s": slug}
            ).scalar_one()
        if taken:
            raise ProvisioningError(f"The subdomain {slug!r} is already in use.")

        db_name = f"ptc_{secrets.token_hex(8)}"
        _create_database(settings, db_name)
        try:
            company, token = _set_up_company(settings, db_name, slug, name, country, owner_email)
            with platform.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO companies (id, slug, name, db_name, features) "
                        "VALUES (:i, :s, :n, :d, :f)"
                    ),
                    {
                        "i": company.id,
                        "s": slug,
                        "n": name.strip(),
                        "d": db_name,
                        "f": sorted(features),
                    },
                )
        except Exception:
            drop_database(settings, db_name)
            raise
    finally:
        platform.dispose()
    company = Company(company.id, slug, name.strip(), db_name, None, "active", features)
    url = f"{settings.public_url(slug)}/accept-invite#token={token}"
    return NewCompany(company, token, url)


def _create_database(settings: Settings, db_name: str) -> None:
    ident = _quote_ident(db_name)
    template = settings.company_template_db
    engine = _admin(admin_url(settings))
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(_GROUP_ROLES)
            password = login_password(settings, db_name).replace("'", "")
            conn.exec_driver_sql(f"CREATE ROLE {ident} LOGIN PASSWORD '{password}'")
            conn.exec_driver_sql(f"GRANT parttrail_app, parttrail_ai_reader TO {ident}")
            copy = f" TEMPLATE {_quote_ident(template)}" if template else ""
            conn.exec_driver_sql(f"CREATE DATABASE {ident}{copy}")
            conn.exec_driver_sql(f"REVOKE ALL ON DATABASE {ident} FROM PUBLIC")
            conn.exec_driver_sql(f"GRANT CONNECT ON DATABASE {ident} TO {ident}")
    except Exception:
        with engine.connect() as conn:
            conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {ident}")
            conn.exec_driver_sql(f"DROP ROLE IF EXISTS {ident}")
        raise
    finally:
        engine.dispose()
    if not template:
        migrate_database(admin_url(settings, db_name))


def _set_up_company(
    settings: Settings, db_name: str, slug: str, name: str, country: str, owner_email: str
) -> tuple[Company, str]:
    """Inside the new database, as the company's own login: its tenant row and owner invite."""
    placeholder = Company(UUID(int=0), slug, name, db_name, None, "active", frozenset())
    engine = create_engine(company_url(settings, placeholder), poolclass=pool.NullPool)
    try:
        with no_tenant_transaction(engine) as conn:
            tenant_id = conn.execute(
                text("SELECT create_tenant(:s, :n, :c)"), {"s": slug, "n": name, "c": country}
            ).scalar_one()
        with tenant_transaction(engine, tenant_id) as conn:
            token, _ = service.create_invite(conn, tenant_id, owner_email, Role.OWNER, None)
            service.audit(conn, tenant_id, "tenant_created", details={"slug": slug})
    finally:
        engine.dispose()
    return Company(tenant_id, slug, name, db_name, None, "active", frozenset()), token


def reset_login(settings: Settings, company: Company) -> None:
    """Set a company login's password again from the current PARTTRAIL_DB_LOGIN_KEY."""
    ident = _quote_ident(company.db_name)
    password = login_password(settings, company.db_name)
    engine = _admin(admin_url(settings, db_host=company.db_host))
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(f"ALTER ROLE {ident} PASSWORD '{password}'")
    finally:
        engine.dispose()


def drop_database(settings: Settings, db_name: str, db_host: str | None = None) -> None:
    """Remove a company database and its login. Connections still open to it are ended."""
    ident = _quote_ident(db_name)
    engine = _admin(admin_url(settings, db_host=db_host))
    try:
        with engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :d AND pid <> pg_backend_pid()"
                ),
                {"d": db_name},
            )
            conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {ident}")
            conn.exec_driver_sql(f"DROP ROLE IF EXISTS {ident}")
    finally:
        engine.dispose()


@dataclass(frozen=True)
class MigrationReport:
    updated: list[str]
    failed: str | None


def migrate_all(
    settings: Settings,
    companies: list[Company],
    migrate: Callable[[URL], None] = migrate_database,
) -> MigrationReport:
    """Platform first, then the template, then each company, early-update companies first.
    Stops at the first failure so a broken migration reaches as few companies as possible."""
    migrate_database(admin_url(settings), section="platform")
    ensure_template(settings)
    ordered = sorted(companies, key=lambda c: (not c.has("early_updates"), c.slug))
    updated: list[str] = []
    for company in ordered:
        try:
            migrate(admin_url(settings, company.db_name, company.db_host))
        except Exception:
            return MigrationReport(updated, company.slug)
        updated.append(company.slug)
    return MigrationReport(updated, None)


def remove_company(settings: Settings, company: Company) -> None:
    """Take a company out of the directory, then drop its database and login."""
    platform = create_engine(admin_url(settings), poolclass=pool.NullPool)
    try:
        with platform.begin() as conn:
            conn.execute(text("DELETE FROM companies WHERE id = :i"), {"i": company.id})
    finally:
        platform.dispose()
    drop_database(settings, company.db_name, company.db_host)


# The web app's own login to the platform database: member of parttrail_platform, nothing more.
WEB_LOGIN = "parttrail_web"


def platform_login(settings: Settings) -> URL:
    """Create (or refresh) the web app's login, its password derived from the login key like
    every company's, and return the database URL the web app should use."""
    password = login_password(settings, WEB_LOGIN)
    engine = _admin(admin_url(settings))
    try:
        with engine.connect() as conn:
            exists = conn.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :n)"), {"n": WEB_LOGIN}
            ).scalar_one()
            verb = "ALTER" if exists else "CREATE"
            conn.exec_driver_sql(
                f"{verb} ROLE {_quote_ident(WEB_LOGIN)} LOGIN PASSWORD '{password}'"
            )
            conn.exec_driver_sql(f"GRANT parttrail_platform TO {_quote_ident(WEB_LOGIN)}")
    finally:
        engine.dispose()
    return make_url(settings.admin_url).set(username=WEB_LOGIN, password=password)


REQUIRED_EXTENSIONS = frozenset({"vector", "pg_trgm", "citext"})
_login_url = company_url  # the rehearsal's way to a company login (replaceable in tests)


@dataclass(frozen=True)
class Check:
    step: str
    problem: str | None = None  # None: passed


def rehearse(settings: Settings) -> list[Check]:
    """Everything a new company needs, tried on the real database server with a throwaway
    company that is removed afterwards: run once before going live, and after server changes."""
    checks: list[Check] = []

    def check(step: str, work: Callable[[], object]) -> bool:
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - every failure is reported, not raised
            checks.append(Check(step, f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}"))
            return False
        checks.append(Check(step))
        return True

    def extensions() -> None:
        engine = create_engine(admin_url(settings), poolclass=pool.NullPool)
        try:
            with engine.connect() as conn:
                found = set(
                    conn.execute(text("SELECT name FROM pg_available_extensions")).scalars()
                )
        finally:
            engine.dispose()
        missing = REQUIRED_EXTENSIONS - found
        if missing:
            raise ProvisioningError(f"missing extensions: {', '.join(sorted(missing))}")

    check("the server has pgvector, pg_trgm and citext", extensions)
    made: list[Company] = []
    slug = f"check-{secrets.token_hex(5)}"
    if not check(
        "a company database and login can be created",
        lambda: made.append(
            create_company(settings, slug, "Rehearsal", "CA", f"owner@{slug}.example").company
        ),
    ):
        return checks
    company = made[0]
    try:

        def own_database() -> None:
            engine = create_engine(_login_url(settings, company), poolclass=pool.NullPool)
            try:
                with tenant_transaction(engine, company.id) as conn:
                    conn.execute(text("SELECT count(*) FROM customers")).scalar_one()
            finally:
                engine.dispose()

        def nothing_else() -> None:
            platform = _login_url(settings, company).set(
                database=make_url(settings.admin_url).database
            )
            engine = create_engine(platform, poolclass=pool.NullPool)
            try:
                with engine.connect():
                    pass
            except OperationalError:
                return  # refused, as it should be
            finally:
                engine.dispose()
            raise ProvisioningError("a company login could open the platform database")

        check("the company's login opens its own database", own_database)
        check("the company's login can't open the platform database", nothing_else)
    finally:
        check("the company can be removed again", lambda: remove_company(settings, company))
    return checks
