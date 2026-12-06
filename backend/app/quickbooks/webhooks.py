"""QuickBooks webhooks: checking they came from Intuit, and which companies changed.

Intuit signs the raw body with HMAC-SHA256, keyed with the app's verifier token, and sends it
base64-encoded in the intuit-signature header. Two payload shapes exist during Intuit's move to
CloudEvents: a JSON array of events (company id in "intuitaccountid"), and the older object
with "eventNotifications" (company id in "realmId"). Both are accepted.

The notification only says *that* something changed; the change sync then fetches *what*.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

MAX_BODY = 1_000_000
MAX_REALM_LENGTH = 64


def signature_ok(body: bytes, signature: str | None, verifier_token: str) -> bool:
    if not signature or not verifier_token:
        return False
    digest = hmac.new(verifier_token.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature.strip())


def _realm(value: Any) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= MAX_REALM_LENGTH:
        return value
    return None


def changed_realms(body: bytes) -> set[str]:
    """The QuickBooks company ids a notification mentions. Empty if it can't be read."""
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return set()
    found: list[str | None] = []
    if isinstance(payload, list):  # CloudEvents
        found = [_realm(e.get("intuitaccountid")) for e in payload if isinstance(e, dict)]
    elif isinstance(payload, dict):  # the older format
        notifications = payload.get("eventNotifications")
        if isinstance(notifications, list):
            found = [_realm(n.get("realmId")) for n in notifications if isinstance(n, dict)]
    return {realm for realm in found if realm}
