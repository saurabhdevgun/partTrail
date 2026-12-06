"""Companies and their databases.

Every company has a database of its own, reached with a login of its own that may connect to
that database and no other. The platform database is only the directory: which companies
exist, which database each uses, what each has switched on, and which QuickBooks company is
linked to which (by fingerprint). No business data is kept there.

    request for acme-trucks.parttrail.app
        -> Directory.by_slug("acme-trucks")        platform database, cached for 30 s
        -> CompanyDatabases.engine(company)        a small pool for that company's database
        -> tenant_transaction(engine, company.id)  row-level security stays on as a second net

Pools are opened when a company is first used and their connections closed after 10 idle
minutes, so a server can serve many companies without running out of connections.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, Row, create_engine, text
from sqlalchemy.engine import URL, make_url

from app.core.config import Settings

PLATFORM_ROLE = "parttrail_platform"
CACHE_SECONDS = 30.0
CACHE_LIMIT = 2000
IDLE_SECONDS = 600.0
SWEEP_EVERY = 60.0


@dataclass(frozen=True)
class Company:
    id: UUID
    slug: str
    name: str
    db_name: str
    db_host: str | None
    status: str
    features: frozenset[str]

    def has(self, feature: str) -> bool:
        return feature in self.features


def login_password(settings: Settings, login: str) -> str:
    """A company database's password, derived from the login key: nothing stored anywhere."""
    digest = hmac.new(
        settings.db_login_key_bytes, b"parttrail-db-login:" + login.encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _with_host(url: URL, db_host: str | None) -> URL:
    if not db_host:
        return url
    host, _, port = db_host.partition(":")
    # A host without a port uses the default port, not the main server's.
    # (URL.set ignores None, so replace the fields directly.)
    return url._replace(host=host, port=int(port) if port else None)


def company_url(settings: Settings, company: Company) -> URL:
    """The company's own login on the company's own database."""
    base = make_url(settings.database_url.get_secret_value())
    return _with_host(
        base.set(
            username=company.db_name,
            password=login_password(settings, company.db_name),
            database=company.db_name,
        ),
        company.db_host,
    )


def admin_url(settings: Settings, database: str | None = None, db_host: str | None = None) -> URL:
    """The admin login, on the platform database or on the database named."""
    base = make_url(settings.admin_url)
    return _with_host(base.set(database=database) if database else base, db_host)


@contextmanager
def platform_transaction(engine: Engine) -> Iterator[Connection]:
    with engine.begin() as conn:
        conn.exec_driver_sql(f"SET LOCAL ROLE {PLATFORM_ROLE}")
        yield conn


_COLUMNS = "id, slug, name, db_name, db_host, status, features"


def _company(row: Row[Any]) -> Company:
    return Company(
        id=row.id,
        slug=row.slug,
        name=row.name,
        db_name=row.db_name,
        db_host=row.db_host,
        status=row.status,
        features=frozenset(row.features),
    )


class Directory:
    """Read access to the platform database, as the web app's platform role."""

    def __init__(
        self,
        engine: Engine,
        ttl: float = CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.engine = engine
        self.ttl = ttl
        self.clock = clock
        self._cache: dict[str, tuple[float, Company | None]] = {}
        self._lock = threading.Lock()

    def by_slug(self, slug: str) -> Company | None:
        """The active company at this subdomain. Answers, including "none", are kept briefly:
        a suspension takes effect within CACHE_SECONDS."""
        slug = slug.lower()
        now = self.clock()
        with self._lock:
            hit = self._cache.get(slug)
            if hit is not None and now - hit[0] < self.ttl:
                return hit[1]
        with platform_transaction(self.engine) as conn:
            row = conn.execute(
                text(f"SELECT {_COLUMNS} FROM companies WHERE slug = :s AND status = 'active'"),  # noqa: S608
                {"s": slug},
            ).one_or_none()
        company = None if row is None else _company(row)
        with self._lock:
            if len(self._cache) >= CACHE_LIMIT:  # someone trying random subdomains
                self._cache.clear()
            self._cache[slug] = (now, company)
        return company

    def forget(self) -> None:
        with self._lock:
            self._cache.clear()

    def get(self, company_id: UUID) -> Company | None:
        with platform_transaction(self.engine) as conn:
            row = conn.execute(
                text(f"SELECT {_COLUMNS} FROM companies WHERE id = :i"),  # noqa: S608
                {"i": company_id},
            ).one_or_none()
        return None if row is None else _company(row)

    def companies(self, slug: str | None = None, include_suspended: bool = False) -> list[Company]:
        with platform_transaction(self.engine) as conn:
            rows = conn.execute(
                text(
                    f"SELECT {_COLUMNS} FROM companies "  # noqa: S608
                    "WHERE (CAST(:s AS text) IS NULL OR slug = lower(:s)) "
                    "AND (:all OR status = 'active') ORDER BY slug"
                ),
                {"s": slug, "all": include_suspended},
            ).all()
        return [_company(r) for r in rows]

    def company_for_realm(self, realm_hash: bytes) -> Company | None:
        with platform_transaction(self.engine) as conn:
            row = conn.execute(
                text(
                    f"SELECT {', '.join('c.' + c for c in _COLUMNS.split(', '))} "  # noqa: S608
                    "FROM realm_index r JOIN companies c ON c.id = r.company_id "
                    "WHERE r.realm_hash = :h AND c.status = 'active'"
                ),
                {"h": realm_hash},
            ).one_or_none()
        return None if row is None else _company(row)

    def claim_realm(self, company_id: UUID, realm_hash: bytes) -> bool:
        """Record that this QuickBooks company is linked here. False if another company has it."""
        with platform_transaction(self.engine) as conn:
            conn.execute(
                text(
                    "INSERT INTO realm_index (realm_hash, company_id) VALUES (:h, :c) "
                    "ON CONFLICT DO NOTHING"
                ),
                {"h": realm_hash, "c": company_id},
            )
            owner = conn.execute(
                text("SELECT company_id FROM realm_index WHERE realm_hash = :h"),
                {"h": realm_hash},
            ).scalar_one_or_none()
        return bool(owner == company_id)

    def release_realm(self, company_id: UUID) -> None:
        with platform_transaction(self.engine) as conn:
            conn.execute(text("DELETE FROM realm_index WHERE company_id = :c"), {"c": company_id})


class CompanyDatabases:
    """One small connection pool per company, opened on first use, emptied when idle."""

    def __init__(
        self,
        settings: Settings,
        idle_seconds: float = IDLE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        pool_size: int = 2,
        max_overflow: int = 4,
    ) -> None:
        self.settings = settings
        self.idle_seconds = idle_seconds
        self.clock = clock
        self.pool_size = pool_size
        self.max_overflow = max_overflow
        self._engines: dict[str, Engine] = {}
        self._used: dict[str, float] = {}
        self._swept = clock()
        self._lock = threading.Lock()

    @staticmethod
    def _key(company: Company) -> str:
        return f"{company.db_name}@{company.db_host or ''}"

    def engine(self, company: Company) -> Engine:
        key = self._key(company)
        now = self.clock()
        with self._lock:
            engine = self._engines.get(key)
            if engine is None:
                engine = create_engine(
                    company_url(self.settings, company),
                    pool_pre_ping=True,
                    pool_size=self.pool_size,
                    max_overflow=self.max_overflow,
                    pool_timeout=10,
                )
                self._engines[key] = engine
            self._used[key] = now
            sweep = now - self._swept >= SWEEP_EVERY
            if sweep:
                self._swept = now
        if sweep:
            self.close_idle()
        return engine

    def close_idle(self) -> int:
        """Close the pooled connections of companies not used for a while. The engine object
        stays, so work still running on it (an import) carries on and reconnects as needed."""
        now = self.clock()
        with self._lock:
            idle = [
                key
                for key, used in self._used.items()
                if now - used >= self.idle_seconds and key in self._engines
            ]
            engines = [self._engines[key] for key in idle]
        for engine in engines:
            engine.dispose()
        return len(engines)

    def forget(self, company: Company) -> None:
        """Close and drop a company's pool (before its database is dropped or moved)."""
        key = self._key(company)
        with self._lock:
            engine = self._engines.pop(key, None)
            self._used.pop(key, None)
        if engine is not None:
            engine.dispose()

    def dispose_all(self) -> None:
        with self._lock:
            engines = list(self._engines.values())
            self._engines.clear()
            self._used.clear()
        for engine in engines:
            engine.dispose()

    @property
    def open_pools(self) -> int:
        return len(self._engines)
