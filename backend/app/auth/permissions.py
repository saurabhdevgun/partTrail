"""Roles and what each one may do. This table is the single source of truth for access rules."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    MANAGER = "manager"
    SALES = "sales"
    VIEWER = "viewer"


class Permission(StrEnum):
    VIEW_INVENTORY = "view_inventory"  # parts, stock on hand
    VIEW_CUSTOMERS = "view_customers"  # customer names and contact details
    VIEW_PRICES = "view_prices"  # selling prices and special-rate history
    VIEW_COSTS = "view_costs"  # purchase costs and margins
    VIEW_MONEY = "view_money"  # money in and out, receivables, revenue
    VIEW_EXPENSES = "view_expenses"  # expenses and bills
    USE_ASSISTANT = "use_assistant"  # the AI chatbot (it only sees what the role may see)
    UPLOAD_DOCUMENTS = "upload_documents"  # receipts, bills, orders, stock lists (own uploads)
    POST_TO_QUICKBOOKS = "post_to_quickbooks"  # confirm drafts and write them to QuickBooks
    MANAGE_USERS = "manage_users"  # invite users, change roles
    MANAGE_COMPANY = "manage_company"  # QuickBooks connection, company settings
    VIEW_AUDIT_LOG = "view_audit_log"


_ALL = frozenset(Permission)

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: _ALL,
    Role.MANAGER: _ALL - {Permission.MANAGE_COMPANY},
    Role.SALES: frozenset(
        {
            Permission.VIEW_INVENTORY,
            Permission.VIEW_CUSTOMERS,
            Permission.VIEW_PRICES,
            Permission.USE_ASSISTANT,
            Permission.UPLOAD_DOCUMENTS,
        }
    ),
    Role.VIEWER: frozenset({Permission.VIEW_INVENTORY}),
}

# Which roles each role may give to other people. Nobody but an owner can create an owner.
ASSIGNABLE_ROLES: dict[Role, frozenset[Role]] = {
    Role.OWNER: frozenset(Role),
    Role.MANAGER: frozenset({Role.MANAGER, Role.SALES, Role.VIEWER}),
    Role.SALES: frozenset(),
    Role.VIEWER: frozenset(),
}

# Owners hold the keys to the company's money data, so they must use 2FA.
ROLES_REQUIRING_2FA = frozenset({Role.OWNER})


def can(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]


def can_assign(actor: Role, target: Role) -> bool:
    return target in ASSIGNABLE_ROLES[actor]
