"""Turning what someone typed into safe search patterns.

Part numbers are compared after removing everything but letters and digits and upper-casing,
so "bc-3030", "BC 3030" and "bc3030" all find BC-3030 (the items table stores that form).
Text patterns escape LIKE's wildcards, so a typed "%" or "_" is matched literally.
"""

from __future__ import annotations

import re

MAX_QUERY = 100
_NOT_ALNUM = re.compile(r"[^A-Za-z0-9]")
_NOT_DIGIT = re.compile(r"\D")
MIN_PHONE_DIGITS = 3


def clean(query: str | None) -> str | None:
    """Trimmed, length-capped, or None when there is nothing to search for."""
    if query is None:
        return None
    cleaned = " ".join(query.split())[:MAX_QUERY]
    return cleaned or None


def part_key(query: str) -> str:
    return _NOT_ALNUM.sub("", query).upper()


def phone_digits(query: str) -> str | None:
    digits = _NOT_DIGIT.sub("", query)
    return digits if len(digits) >= MIN_PHONE_DIGITS else None


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def contains(value: str) -> str:
    return f"%{_escape(value)}%"


def prefix(value: str) -> str:
    return f"{_escape(value)}%"
