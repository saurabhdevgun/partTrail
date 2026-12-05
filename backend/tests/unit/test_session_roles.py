import os
import uuid

import pytest

if not os.environ.get("CI"):
    pytest.importorskip("sqlalchemy", reason="sqlalchemy not installed")

from app.db.session import APP_ROLE, check_role, tenant_transaction  # noqa: E402

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("role", ["parttrail_app", "parttrail_ai_reader"])
def test_known_roles_are_allowed(role: str) -> None:
    assert check_role(role) == role


@pytest.mark.parametrize(
    "role", ["postgres", "parttrail_app; DROP TABLE items", "", "PARTTRAIL_APP"]
)
def test_unknown_roles_are_refused(role: str) -> None:
    with pytest.raises(ValueError, match="unknown database role"):
        check_role(role)


def test_tenant_id_must_be_a_uuid() -> None:
    with pytest.raises(TypeError), tenant_transaction(None, "not-a-uuid"):  # type: ignore[arg-type]
        pass


def test_unknown_role_is_refused_before_touching_the_database() -> None:
    with pytest.raises(ValueError), tenant_transaction(None, uuid.uuid4(), role="postgres"):  # type: ignore[arg-type]
        pass


def test_default_role_is_the_app_role() -> None:
    assert APP_ROLE == "parttrail_app"


def test_make_engine_uses_configured_url_without_connecting() -> None:
    from app.core.config import Settings
    from app.db.session import make_engine

    engine = make_engine(Settings(database_url="postgresql+psycopg://u:secret@db.example.com/x"))
    assert engine.url.host == "db.example.com"
    assert engine.url.drivername == "postgresql+psycopg"
    assert "secret" not in repr(engine)
