"""What going live needs from the database server: the web app's own login, and a rehearsal
of creating and removing a company, run once on the real server before the first customer."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.engine import URL

from app import cli, provisioning
from app.companies import admin_url, login_password
from app.core.config import Settings

from .conftest import DB_URL

pytestmark = pytest.mark.db


def leftovers(engine: Engine) -> list[str]:
    with engine.connect() as conn:
        return list(
            conn.execute(text("SELECT slug FROM companies WHERE slug LIKE 'check-%'")).scalars()
        )


def test_the_web_app_gets_a_login_that_reads_the_directory_only(settings: Settings) -> None:
    url = provisioning.platform_login(settings)
    assert url.username == "parttrail_web"
    assert url.password == login_password(settings, "parttrail_web")
    assert provisioning.platform_login(settings) == url  # running it again refreshes it
    web = create_engine(url, poolclass=pool.NullPool)
    try:
        with web.connect() as conn:
            conn.execute(text("SELECT count(*) FROM companies")).scalar_one()
            with pytest.raises(Exception, match="permission denied"):
                conn.execute(text("CREATE TABLE nope (x int)"))
    finally:
        web.dispose()


def test_the_rehearsal_passes_and_leaves_nothing_behind(settings: Settings, engine: Engine) -> None:
    checks = provisioning.rehearse(settings)
    assert [c.problem for c in checks] == [None] * 5, checks
    assert leftovers(engine) == []


def test_the_rehearsal_reports_what_fails(
    settings: Settings, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provisioning, "REQUIRED_EXTENSIONS", frozenset({"vector", "no_such_ext"}))
    # A company login that could open everything: what the rehearsal must catch.
    monkeypatch.setattr(provisioning, "_login_url", lambda s, c: admin_url(s))
    checks = {c.step: c.problem for c in provisioning.rehearse(settings)}
    assert checks["the server has pgvector, pg_trgm and citext"] == (
        "ProvisioningError: missing extensions: no_such_ext"
    )
    assert checks["the company's login opens its own database"] is not None
    assert checks["the company's login can't open the platform database"] == (
        "ProvisioningError: a company login could open the platform database"
    )
    assert checks["the company can be removed again"] is None
    assert leftovers(engine) == []

    def refused(*_a: object, **_k: object) -> None:
        raise provisioning.ProvisioningError("no room")

    monkeypatch.setattr(provisioning, "create_company", refused)
    failed = provisioning.rehearse(settings)
    assert failed[-1] == provisioning.Check(
        "a company database and login can be created", "ProvisioningError: no room"
    )


def test_the_commands(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    login = URL.create(
        "postgresql+psycopg", "parttrail_web", "pw", "db.example", 25060, "parttrail"
    )
    monkeypatch.setattr(provisioning, "platform_login", lambda s: login)
    assert cli.main(["platform-login"]) == 0
    assert capsys.readouterr().out.strip() == (
        "postgresql+psycopg://parttrail_web:pw@db.example:25060/parttrail"
    )
    results = [provisioning.Check("a"), provisioning.Check("b", "Boom: no")]
    monkeypatch.setattr(provisioning, "rehearse", lambda s: results)
    assert cli.main(["check-database"]) == 1
    assert capsys.readouterr().out.splitlines() == ["✓ a", "✗ b: Boom: no"]
    monkeypatch.setattr(provisioning, "rehearse", lambda s: results[:1])
    assert cli.main(["check-database"]) == 0
