"""Webhook signatures and payloads, in both of Intuit's formats."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from app.quickbooks import webhooks

pytestmark = pytest.mark.unit

TOKEN = "verifier-token"


def sign(body: bytes, token: str = TOKEN) -> str:
    return base64.b64encode(hmac.new(token.encode(), body, hashlib.sha256).digest()).decode()


class TestSignature:
    def test_valid(self) -> None:
        body = b'[{"intuitaccountid":"310687"}]'
        assert webhooks.signature_ok(body, sign(body), TOKEN)

    def test_surrounding_spaces_are_ignored(self) -> None:
        body = b"{}"
        assert webhooks.signature_ok(body, f" {sign(body)} ", TOKEN)

    @pytest.mark.parametrize(
        ("body", "signature", "token"),
        [
            (b"{}", None, TOKEN),
            (b"{}", "", TOKEN),
            (b"{}", sign(b"{}"), ""),
            (b"{} ", sign(b"{}"), TOKEN),  # the body changed
            (b"{}", sign(b"{}", "other-token"), TOKEN),
            (b"{}", sign(b"{}").lower(), TOKEN),  # base64 is case-sensitive
        ],
    )
    def test_invalid(self, body: bytes, signature: str | None, token: str) -> None:
        assert not webhooks.signature_ok(body, signature, token)


class TestChangedRealms:
    def test_cloudevents(self) -> None:
        body = json.dumps(
            [
                {"specversion": "1.0", "type": "qbo.invoice.created.v1", "intuitaccountid": "1"},
                {"type": "qbo.customer.merged.v1", "intuitaccountid": "2"},
                {"type": "qbo.bill.updated.v1", "intuitaccountid": "1"},
                {"type": "no account"},
                "junk",
            ]
        ).encode()
        assert webhooks.changed_realms(body) == {"1", "2"}

    def test_legacy(self) -> None:
        body = json.dumps(
            {
                "eventNotifications": [
                    {"realmId": "310687", "dataChangeEvent": {"entities": []}},
                    {"realmId": 5},
                    "junk",
                ]
            }
        ).encode()
        assert webhooks.changed_realms(body) == {"310687"}

    @pytest.mark.parametrize(
        "body",
        [
            b"not json",
            b"\xff\xfe",
            b"null",
            b'"text"',
            b'{"eventNotifications": "x"}',
            b"{}",
            json.dumps([{"intuitaccountid": "x" * 65}]).encode(),
            json.dumps([{"intuitaccountid": ""}]).encode(),
        ],
    )
    def test_nothing_usable(self, body: bytes) -> None:
        assert webhooks.changed_realms(body) == set()
