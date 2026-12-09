"""Which account a new part starts with: the only one, else the one named like QuickBooks'."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from app.api.documents import _pick


def account(name: str) -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), name=name)


def test_the_only_account_is_used() -> None:
    only = account("Parts sales")
    assert _pick([only], "sales of product") == only.id


def test_among_several_the_one_named_like_quickbooks_default() -> None:
    discounts, product = account("Sales Discounts"), account("Sales of Product Income")
    assert _pick([discounts, product], "sales of product", "sales") == product.id


def test_a_later_word_is_a_fallback() -> None:
    other, sales = account("Freight"), account("Parts Sales")
    assert _pick([other, sales], "sales of product", "sales") == sales.id


def test_none_when_it_cannot_tell() -> None:
    assert _pick([account("A"), account("B")], "inventory") is None
    assert _pick([], "inventory") is None
