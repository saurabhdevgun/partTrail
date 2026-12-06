"""Company database logins and the per-company connection pools (no database needed)."""

from __future__ import annotations

import base64
from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy")

from app.companies import (  # noqa: E402
    SWEEP_EVERY,
    Company,
    CompanyDatabases,
    admin_url,
    company_url,
    login_password,
)
from app.core.config import Settings  # noqa: E402

pytestmark = pytest.mark.unit

SETTINGS = Settings(
    database_url="postgresql+psycopg://platform:secret@db.internal:5432/parttrail",
    admin_database_url="postgresql+psycopg://admin:root@db.internal:5432/parttrail",
)


def company(db_name: str = "ptc_0123456789abcdef", db_host: str | None = None) -> Company:
    return Company(uuid4(), "acme", "Acme", db_name, db_host, "active", frozenset({"x"}))


def test_passwords_are_derived_per_login_and_never_the_key() -> None:
    a = login_password(SETTINGS, "ptc_0000000000000001")
    assert a == login_password(SETTINGS, "ptc_0000000000000001")
    assert a != login_password(SETTINGS, "ptc_0000000000000002")
    other = Settings(db_login_key=base64.urlsafe_b64encode(bytes(range(32))).decode())
    assert a != login_password(other, "ptc_0000000000000001")
    assert len(a) == 43 and "=" not in a and "'" not in a


def test_company_url_uses_its_own_login_and_database() -> None:
    url = company_url(SETTINGS, company())
    assert (url.username, url.database, url.host, url.port) == (
        "ptc_0123456789abcdef",
        "ptc_0123456789abcdef",
        "db.internal",
        5432,
    )
    assert url.password == login_password(SETTINGS, "ptc_0123456789abcdef")


@pytest.mark.parametrize(
    ("db_host", "host", "port"),
    [("big-1.internal", "big-1.internal", None), ("big-1.internal:6432", "big-1.internal", 6432)],
)
def test_a_company_moved_to_its_own_server(db_host: str, host: str, port: int | None) -> None:
    url = company_url(SETTINGS, company(db_host=db_host))
    assert (url.host, url.port) == (host, port)


def test_admin_url_on_the_platform_or_a_company_database() -> None:
    assert admin_url(SETTINGS).database == "parttrail"
    url = admin_url(SETTINGS, "ptc_0123456789abcdef", "big-1.internal:6432")
    assert (url.username, url.database, url.host, url.port) == (
        "admin",
        "ptc_0123456789abcdef",
        "big-1.internal",
        6432,
    )


def test_company_features() -> None:
    assert company().has("x") and not company().has("y")


class TestPools:
    def test_one_pool_per_company_reused(self) -> None:
        dbs = CompanyDatabases(SETTINGS)
        a, b = company("ptc_000000000000000a"), company("ptc_000000000000000b")
        assert dbs.engine(a) is dbs.engine(a)
        assert dbs.engine(a) is not dbs.engine(b)
        assert dbs.open_pools == 2
        dbs.forget(a)
        dbs.forget(a)  # twice is harmless
        assert dbs.open_pools == 1
        dbs.dispose_all()
        assert dbs.open_pools == 0

    def test_idle_pools_are_emptied_but_kept(self) -> None:
        now = [0.0]
        dbs = CompanyDatabases(SETTINGS, idle_seconds=600, clock=lambda: now[0])
        quiet, busy = company("ptc_000000000000000a"), company("ptc_000000000000000b")
        engine = dbs.engine(quiet)
        dbs.engine(busy)
        now[0] = 500.0
        dbs.engine(busy)
        now[0] = 650.0
        assert dbs.close_idle() == 1  # only the quiet one
        assert dbs.engine(quiet) is engine  # same engine, reconnects on next use
        assert dbs.open_pools == 2

    def test_idle_check_runs_by_itself_now_and_then(self) -> None:
        now = [0.0]
        dbs = CompanyDatabases(SETTINGS, idle_seconds=10, clock=lambda: now[0])
        dbs.engine(company("ptc_000000000000000a"))
        swept: list[int] = []
        original = dbs.close_idle
        dbs.close_idle = lambda: swept.append(original()) or 0  # type: ignore[method-assign]
        now[0] = SWEEP_EVERY / 2
        dbs.engine(company("ptc_000000000000000b"))
        assert swept == []
        now[0] = SWEEP_EVERY + 1
        dbs.engine(company("ptc_000000000000000b"))
        assert swept == [1]


def test_only_plain_names_reach_sql() -> None:
    from app import provisioning

    assert provisioning._quote_ident("ptc_00ff") == '"ptc_00ff"'
    for bad in ('x"; drop', "Upper", "a b"):
        with pytest.raises(ValueError, match="unsafe identifier"):
            provisioning._quote_ident(bad)


def test_no_template_configured_means_nothing_to_prepare() -> None:
    from app import provisioning

    assert provisioning.ensure_template(Settings(company_template_db="")) is False
