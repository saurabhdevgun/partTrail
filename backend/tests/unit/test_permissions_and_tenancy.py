import pytest

from app.auth.permissions import (
    ROLE_PERMISSIONS,
    ROLES_REQUIRING_2FA,
    Permission,
    Role,
    can,
    can_assign,
)
from app.tenancy import UnknownHostError, parse_host

pytestmark = pytest.mark.unit

P = Permission

# The access matrix in plain sight. Changing a role's powers must change this table on purpose.
EXPECTED = {
    Role.OWNER: set(P),
    Role.MANAGER: set(P) - {P.MANAGE_COMPANY},
    Role.SALES: {
        P.VIEW_INVENTORY,
        P.VIEW_CUSTOMERS,
        P.VIEW_PRICES,
        P.USE_ASSISTANT,
        P.UPLOAD_DOCUMENTS,
    },
    Role.VIEWER: {P.VIEW_INVENTORY},
}


@pytest.mark.parametrize("role", list(Role))
def test_role_permissions_match_the_agreed_matrix(role: Role) -> None:
    assert set(ROLE_PERMISSIONS[role]) == EXPECTED[role]


def test_every_role_has_an_entry() -> None:
    assert set(ROLE_PERMISSIONS) == set(Role)


@pytest.mark.parametrize(
    "permission",
    [
        P.VIEW_COSTS,
        P.VIEW_MONEY,
        P.VIEW_EXPENSES,
        P.MANAGE_USERS,
        P.VIEW_AUDIT_LOG,
        P.POST_TO_QUICKBOOKS,
    ],
)
def test_sales_cannot_see_money_or_manage(permission: Permission) -> None:
    assert not can(Role.SALES, permission)


def test_sales_can_look_up_special_prices() -> None:
    assert can(Role.SALES, P.VIEW_PRICES)


def test_only_owner_manages_company() -> None:
    assert [r for r in Role if can(r, P.MANAGE_COMPANY)] == [Role.OWNER]


@pytest.mark.parametrize(
    ("actor", "target", "allowed"),
    [
        (Role.OWNER, Role.OWNER, True),
        (Role.OWNER, Role.VIEWER, True),
        (Role.MANAGER, Role.OWNER, False),
        (Role.MANAGER, Role.MANAGER, True),
        (Role.MANAGER, Role.SALES, True),
        (Role.SALES, Role.VIEWER, False),
        (Role.VIEWER, Role.VIEWER, False),
    ],
)
def test_who_can_give_which_role(actor: Role, target: Role, allowed: bool) -> None:
    assert can_assign(actor, target) is allowed


def test_owners_must_use_2fa() -> None:
    assert Role.OWNER in ROLES_REQUIRING_2FA


class TestParseHost:
    @pytest.mark.parametrize(
        ("host", "slug"),
        [
            ("acme-trucks.parttrail.app", "acme-trucks"),
            ("ACME-Trucks.PartTrail.app", "acme-trucks"),
            ("acme-trucks.parttrail.app:443", "acme-trucks"),
            ("acme-trucks.parttrail.app.", "acme-trucks"),
            ("parttrail.app", None),
            ("www.parttrail.app", None),
        ],
    )
    def test_known_hosts(self, host: str, slug: str | None) -> None:
        assert parse_host(host, "parttrail.app").slug == slug

    @pytest.mark.parametrize(
        "host",
        [
            "evil.example.com",
            "parttrail.app.evil.com",
            "evilparttrail.app",
            "a.b.parttrail.app",
            "x.parttrail.app",
            "-acme.parttrail.app",
            "acme_trucks.parttrail.app",
            "[::1]:8000",
            "",
        ],
    )
    def test_unknown_hosts_are_refused(self, host: str) -> None:
        with pytest.raises(UnknownHostError):
            parse_host(host, "parttrail.app")

    def test_localhost_subdomains_for_development(self) -> None:
        assert parse_host("acme-trucks.localhost:8000", "localhost").slug == "acme-trucks"
        assert parse_host("localhost:5173", "localhost").slug is None
