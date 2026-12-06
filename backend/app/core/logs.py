"""Structured server logs with personal and payment data masked before anything is written.

Every line is one JSON object: time, level, event, request id, company, user and any fields.

What never reaches a log line:
  - card numbers (any 13-19 digit number passing the Luhn check)   -> [card ****1234]
  - Canadian SIN / US SSN                                             -> [gov-id]
  - phone numbers                                                     -> [phone]
  - passwords, tokens, keys, cookies, codes, secrets (by field name)  -> [secret]
  - long random strings that look like tokens                         -> [token]
  - emails and people's / companies' names                            -> email:3f9a1c0b2e
  - the last part of IP addresses                                     -> 203.0.113.0

Emails and names become keyed pseudonyms: the same email always gives the same tag, so you can
follow one person through the logs, but the tag cannot be turned back into the email without
the server's key. Masking is used rather than encryption because logs must stay searchable and
log tools should never hold keys; the full, encrypted record of who did what is the audit log.
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import sys
import traceback
from datetime import UTC, datetime
from typing import Any

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)
tenant_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("tenant", default=None)
user_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("user", default=None)

SECRET_KEYS = re.compile(
    r"(pass(word)?|secret|token|authori[sz]ation|cookie|api[_-]?key|private|credential|"
    r"^code$|otp|totp|csrf|session|signature|seed|^key$|data_key)",
    re.IGNORECASE,
)
NAME_KEYS = re.compile(r"(^|_)(name|full_name|display_name|first_name|last_name|payee)$", re.I)
EMAIL_KEYS = re.compile(r"(^|_)e?mail$", re.IGNORECASE)
PHONE_KEYS = re.compile(r"(^|_)(phone|mobile|fax)$", re.IGNORECASE)
IP_KEYS = re.compile(r"(^|_)ip$", re.IGNORECASE)
ADDRESS_KEYS = re.compile(r"(^|_)(address|street|postal_code|zip)$", re.IGNORECASE)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CARD_RE = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
SSN_RE = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
SIN_RE = re.compile(r"(?<![\d-])\d{3}[ -]\d{3}[ -]\d{3}(?![\d-])")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\w)")
TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?![0-9a-fA-F]{8}-[0-9a-fA-F]{4}-)[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])"
)
BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
MAX_DEPTH = 8


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


class Redactor:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def pseudonym(self, kind: str, value: str) -> str:
        tag = hmac.new(self._key, f"{kind}:{value.strip().lower()}".encode(), hashlib.sha256)
        return f"{kind}:{tag.hexdigest()[:10]}"

    def text(self, value: str) -> str:
        value = BEARER_RE.sub(lambda m: f"{m.group(1)} [secret]", value)
        value = EMAIL_RE.sub(lambda m: self.pseudonym("email", m.group(0)), value)

        def card(m: re.Match[str]) -> str:
            digits = re.sub(r"\D", "", m.group(0))
            if 13 <= len(digits) <= 19 and _luhn_ok(digits):
                return f"[card ****{digits[-4:]}]"
            return m.group(0)

        value = CARD_RE.sub(card, value)

        value = SSN_RE.sub("[gov-id]", value)
        value = SIN_RE.sub(
            lambda m: "[gov-id]" if _luhn_ok(re.sub(r"\D", "", m.group(0))) else m.group(0), value
        )
        value = PHONE_RE.sub("[phone]", value)
        return TOKEN_RE.sub("[token]", value)

    def ip(self, value: str) -> str:
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            return self.text(value)
        prefix = 24 if addr.version == 4 else 48
        return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False).network_address)

    def field(self, key: str, value: Any, depth: int = 0) -> Any:
        if value is None or isinstance(value, bool | int | float):
            return value
        if SECRET_KEYS.search(key):
            return "[secret]"
        if isinstance(value, str):
            if EMAIL_KEYS.search(key):
                return self.pseudonym("email", value)
            if NAME_KEYS.search(key):
                return self.pseudonym("name", value)
            if PHONE_KEYS.search(key):
                return "[phone]"
            if ADDRESS_KEYS.search(key):
                return "[address]"
            if IP_KEYS.search(key):
                return self.ip(value)
        return self.value(value, depth)

    def value(self, value: Any, depth: int = 0) -> Any:
        if depth > MAX_DEPTH:
            return "[too deep]"
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {str(k): self.field(str(k), v, depth + 1) for k, v in value.items()}
        if isinstance(value, list | tuple | set):
            return [self.value(v, depth + 1) for v in value]
        if value is None or isinstance(value, bool | int | float):
            return value
        return self.text(str(value))


# Fields the logging module puts on every record; anything else came from `extra=`.
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self.redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": self.redactor.text(record.getMessage()),
        }
        for name, var in (
            ("request_id", request_id_var),
            ("tenant", tenant_var),
            ("user", user_var),
        ):
            value = var.get()
            if value:
                line[name] = value
        extras = {k: v for k, v in vars(record).items() if k not in _STANDARD and k not in line}
        line.update(self.redactor.value(extras))
        if record.exc_info:
            line["error"] = self.redactor.text(
                "".join(traceback.format_exception(*record.exc_info)).strip()
            )
        return json.dumps(line, default=str, ensure_ascii=False)


def setup_logging(level: str, redactor: Redactor) -> None:
    """Send every log record, from us or from libraries, through the masking JSON formatter."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(redactor))
    handler.set_name("parttrail")
    root = logging.getLogger()
    root.handlers = [h for h in root.handlers if h.get_name() != "parttrail"] + [handler]
    root.setLevel(level)
    # Libraries that would log full URLs (with query strings) or their own access lines.
    # (httpx 2 logs under "httpx2" and "httpcore2".)
    for noisy in ("httpx", "httpx2", "httpcore", "httpcore2", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
