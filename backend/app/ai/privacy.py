"""Masking personal details before anything is sent to an AI model, and putting them back in
the answer.

The model sees "[CUSTOMER_1] owes $6,120" instead of "Ridgeway Haulage owes $6,120", and
"[EMAIL_1]" instead of an address. Names the caller knows about (customers, vendors, staff) are
replaced, as are any emails and phone numbers. Card and social insurance numbers are removed
outright and never come back. The same value always gets the same placeholder within one
conversation, so the model can still reason about who is who.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# North American numbers: (905) 555-0142, 905.555.0142, +1 905 555 0142, 9055550142
PHONE = re.compile(r"(?<![\w$])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?![\w])")
LONG_NUMBER = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
SIN = re.compile(r"(?<!\d)\d{3}[ -]?\d{3}[ -]?\d{3}(?!\d)")
TOKEN = re.compile(r"\[([A-Z]+)_(\d+)\]")


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


class Masker:
    """One per conversation: placeholders stay consistent across every message in it."""

    def __init__(self, names: Iterable[tuple[str, str]] = ()) -> None:
        self._token_for: dict[tuple[str, str], str] = {}
        self._value_for: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        self._names: list[tuple[str, str]] = []
        self._kind_of: dict[str, str] = {}
        self._pattern: re.Pattern[str] | None = None
        self.add_names(names)

    def add_names(self, names: Iterable[tuple[str, str]]) -> None:
        """Names to hide, as (kind, name): ("customer", "Ridgeway Haulage")."""
        known = {name for _, name in self._names}
        for kind, name in names:
            cleaned = " ".join(name.split())
            if len(cleaned) >= 2 and cleaned not in known:
                self._names.append((kind.upper(), cleaned))
                known.add(cleaned)
        # Longest first, so "Ridgeway Haulage Ltd" is replaced before "Ridgeway Haulage".
        self._names.sort(key=lambda pair: -len(pair[1]))
        # One pattern for all names: a company can have thousands of customers.
        self._kind_of = {}
        for kind, name in self._names:
            self._kind_of.setdefault(name.casefold(), kind)
        self._pattern = (
            re.compile(
                r"(?<![\w])(?:"
                + "|".join(re.escape(name) for _, name in self._names)
                + r")(?![\w])",
                re.IGNORECASE,
            )
            if self._names
            else None
        )

    def _token(self, kind: str, value: str, same_as: str | None = None) -> str:
        key = (kind, same_as if same_as is not None else value.casefold())
        if key not in self._token_for:
            self._counts[kind] = self._counts.get(kind, 0) + 1
            token = f"[{kind}_{self._counts[kind]}]"
            self._token_for[key] = token
            self._value_for[token] = value
        return self._token_for[key]

    def mask(self, text: str) -> str:
        def card(match: re.Match[str]) -> str:
            digits = re.sub(r"\D", "", match.group(0))
            return "[CARD]" if 13 <= len(digits) <= 19 and luhn_ok(digits) else match.group(0)

        def sin(match: re.Match[str]) -> str:
            digits = re.sub(r"\D", "", match.group(0))
            return "[SIN]" if luhn_ok(digits) and digits[0] not in "08" else match.group(0)

        text = LONG_NUMBER.sub(card, text)
        text = SIN.sub(sin, text)
        text = EMAIL.sub(lambda m: self._token("EMAIL", m.group(0)), text)
        text = PHONE.sub(
            lambda m: self._token("PHONE", m.group(0), re.sub(r"\D", "", m.group(0))[-10:]), text
        )
        if self._pattern is not None:
            text = self._pattern.sub(self._name_token, text)
        return text

    def _name_token(self, match: re.Match[str]) -> str:
        return self._token(self._kind_of[match.group(0).casefold()], match.group(0))

    def unmask(self, text: str) -> str:
        """Put back what was masked; placeholders the model invented stay as they are."""
        return TOKEN.sub(lambda m: self._value_for.get(m.group(0), m.group(0)), text)

    def unmask_sql(self, sql: str) -> str:
        """Put names back into SQL the model wrote, where they sit inside '...' strings:
        quotes in a name are doubled so "O'Neil Towing" stays one string."""
        return TOKEN.sub(
            lambda m: self._value_for.get(m.group(0), m.group(0)).replace("'", "''"), sql
        )
