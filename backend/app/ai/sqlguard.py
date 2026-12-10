"""Checks SQL written by the AI before it runs.

This is one layer of several (see migration 0010): the query also runs as a read-only role
that can only read the `ai` views, under row-level security, in a read-only transaction with a
time limit. The checker is strict on purpose. A good question rejected costs a rephrase, while
a bad query accepted could cost far more, so anything it doesn't recognise is refused.

Accepted: one SELECT (or WITH ... SELECT) over the views the person's role allows, using an
approved list of functions. Refused: anything that writes or changes settings, any other schema
or system catalogue, comments, dollar-quoted or escape strings, and unknown functions (which is
what stops set_config() from switching the company).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

MAX_LENGTH = 4000
ROW_LIMIT = 200


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


class UnsafeSql(ValueError):
    """The query was refused; the message says why, in words the model can act on."""


FUNCTIONS = _words(
    """
    abs age array_agg avg bool_and bool_or btrim ceil ceiling char coalesce concat concat_ws
    count cume_dist date date_part date_trunc decimal dense_rank extract first_value floor
    generate_series greatest initcap lag last_value lead least left length lower lpad ltrim
    make_date max min mod nth_value ntile nullif numeric percent_rank percentile_cont
    percentile_disc position power rank regexp_replace replace right round row_number rpad
    rtrim sign split_part sqrt stddev string_agg substr substring sum to_char trim trunc upper
    varchar variance
    """
)

# Keywords that may be followed by "(" without being a function call.
KEYWORDS_BEFORE_PAREN = _words(
    """
    all and any array as between by case cast distinct else except exists filter from group
    having ilike in intersect is join lateral like limit not offset on or over row select some
    then union using values when where with within
    """
)

FORBIDDEN = _words(
    """
    alter analyze begin call checkpoint cluster comment commit copy create deallocate delete
    discard do drop execute explain grant import insert into listen load lock merge notify
    prepare refresh reindex release reset revoke rollback savepoint set show
    transaction truncate unlisten update vacuum
    """
)

BLOCKED_NAMES = _words(
    """
    ai public information_schema regclass regcollation regconfig regdictionary regnamespace
    regoper regoperator regproc regprocedure regrole regtype
    """
)

_TOKEN = re.compile(
    r"""
    (?P<space>\s+)
  | (?P<comment>--|/\*)
  | (?P<string>'(?:[^']|'')*')
  | (?P<unterminated>')
  | (?P<quoted>"(?:[^"]|"")+")
  | (?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<dollar>\$)
  | (?P<cast>::)
  | (?P<symbol><>|<=|>=|!=|\|\||[(),.;*+\-/%<>=\[\]:&|^~!@#?])
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class Token:
    kind: str  # "word", "quoted", "string", "number", "symbol", "cast"
    text: str  # lower-cased for words and quoted names
    start: int
    end: int


def tokens(sql: str) -> list[Token]:
    out: list[Token] = []
    pos = 0
    while pos < len(sql):
        m = _TOKEN.match(sql, pos)
        if m is None:
            raise UnsafeSql(f"unexpected character {sql[pos]!r}")
        kind = m.lastgroup or ""
        if kind == "comment":
            raise UnsafeSql("comments are not allowed")
        if kind == "unterminated":
            raise UnsafeSql("a string is not closed")
        if kind == "dollar":
            raise UnsafeSql("$ quoting and parameters are not allowed")
        if kind != "space":
            raw = m.group(0)
            text = raw.lower() if kind == "word" else raw
            if kind == "quoted":
                text = raw[1:-1].replace('""', '"').lower()
            out.append(Token(kind, text, m.start(), m.end()))
        pos = m.end()
    return out


def _is_name(token: Token) -> bool:
    return token.kind in ("word", "quoted")


def check(sql: str, allowed_views: Iterable[str], all_views: Iterable[str]) -> str:
    """Return the query wrapped with a row limit, or raise UnsafeSql."""
    sql = sql.strip()
    while sql.endswith(";"):
        sql = sql[:-1].rstrip()
    if not sql:
        raise UnsafeSql("the query is empty")
    if len(sql) > MAX_LENGTH:
        raise UnsafeSql(f"the query is longer than {MAX_LENGTH} characters")
    toks = tokens(sql)
    allowed = frozenset(allowed_views)
    hidden = frozenset(all_views) - allowed

    if toks[0].kind != "word" or toks[0].text not in ("select", "with"):
        raise UnsafeSql("only a single SELECT query is allowed")

    for i, tok in enumerate(toks):
        before = toks[i - 1] if i else None
        after = toks[i + 1] if i + 1 < len(toks) else None
        if tok.kind == "symbol" and tok.text == ";":
            raise UnsafeSql("only one statement is allowed")
        if (
            tok.kind == "string"
            and before is not None
            and before.kind == "word"
            and before.end == tok.start
        ):
            raise UnsafeSql("prefixed strings such as E'...' are not allowed")
        if tok.kind == "symbol" and tok.text == "&" and before is not None and before.text == "u":
            raise UnsafeSql("unicode escapes are not allowed")
        if not _is_name(tok):
            continue
        name = tok.text
        if tok.kind == "word" and name in FORBIDDEN:
            raise UnsafeSql(f"{name.upper()} is not allowed: the query may only read data")
        if name.startswith("pg_") or name in BLOCKED_NAMES:
            raise UnsafeSql(f"{name} is not available: use only the views listed")
        if name in hidden:
            raise UnsafeSql(f"{name} is not available to this person")
        if after is not None and after.kind == "symbol" and after.text == "(":
            if tok.kind == "word" and name in KEYWORDS_BEFORE_PAREN:
                continue
            if before is not None and before.kind == "symbol" and before.text == ".":
                raise UnsafeSql("functions may not be named with a schema")
            if name not in FUNCTIONS:
                raise UnsafeSql(f"the function {name}() is not allowed")
    # The query was checked above; wrapping it caps the rows and keeps it to one statement.
    return f"SELECT * FROM (\n{sql}\n) AS answer LIMIT {ROW_LIMIT + 1}"  # noqa: S608


def views_used(sql: str, views: Iterable[str]) -> list[str]:
    """The views a checked query reads from, in the order of the list given."""
    try:
        words = {t.text for t in tokens(sql) if t.kind in ("word", "quoted")}
    except UnsafeSql:
        return []
    return [v for v in views if v in words]
