"""Is a result right? Lenient about form (extra columns, column names, row order, "4100" vs
"4100.00", upper or lower case), strict about substance (the number, the names, the order when
asked for "the most").
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.ai.assistant import Table


def _text(value: str | None) -> str:
    folded = unicodedata.normalize("NFKC", value or "").casefold().strip()
    return " ".join(folded.split())


def _number(value: str | None) -> Decimal | None:
    try:
        number = Decimal((value or "").replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


@dataclass(frozen=True)
class Number:
    """Exactly one row, holding this number in some column."""

    value: Decimal
    tolerance: Decimal = Decimal("0.01")

    def check(self, table: Table) -> str | None:
        if len(table.rows) != 1:
            return f"expected one row holding {self.value}, got {len(table.rows)} rows"
        numbers = [n for n in (_number(v) for v in table.rows[0]) if n is not None]
        if any(abs(n - self.value) <= self.tolerance for n in numbers):
            return None
        return f"expected {self.value}, got {', '.join(str(n) for n in numbers) or 'no number'}"


@dataclass(frozen=True)
class First:
    """The first row names one of these (e.g. "who owes the most")."""

    names: tuple[str, ...]

    def check(self, table: Table) -> str | None:
        if not table.rows:
            return f"expected {self.names[0]} first, got no rows"
        wanted = {_text(n) for n in self.names}
        if any(_text(v) in wanted for v in table.rows[0]):
            return None
        return f"expected {self.names[0]} first, got {table.rows[0]}"


@dataclass(frozen=True)
class Names:
    """Some column holds exactly one of these sets (e.g. part numbers or part names). A name
    listed twice still counts once: the set is what's asked for."""

    choices: tuple[frozenset[str], ...]

    @staticmethod
    def of(*sets: set[str]) -> Names:
        return Names(tuple(frozenset(_text(v) for v in s) for s in sets))

    def check(self, table: Table) -> str | None:
        columns = list(zip(*table.rows, strict=True)) if table.rows else [()]
        for column in columns:
            found = frozenset(_text(v) for v in column)
            if found in self.choices:
                return None
        wanted = sorted(self.choices[0])
        return f"expected exactly {wanted}, got rows {table.rows[:5]}"


Expect = Number | First | Names
