"""Server logs never contain personal, payment or secret data."""

from __future__ import annotations

import io
import json
import logging

import pytest

from app.core.logs import (
    JsonFormatter,
    Redactor,
    request_id_var,
    setup_logging,
    tenant_var,
    user_var,
)

pytestmark = pytest.mark.unit

R = Redactor(b"k" * 32)


class TestText:
    @pytest.mark.parametrize(
        "card",
        [
            "4111111111111111",
            "4111 1111 1111 1111",
            "4111-1111-1111-1111",
            "5500 0000 0000 0004",
            "378282246310005",  # Amex, 15 digits
        ],
    )
    def test_card_numbers_keep_only_last_four(self, card: str) -> None:
        out = R.text(f"paid with {card} today")
        assert out.startswith("paid with [card ****")
        assert card not in out
        assert out.endswith(" today")

    @pytest.mark.parametrize("number", ["1234567890123456", "2026120500001234"])
    def test_numbers_that_are_not_cards_are_kept(self, number: str) -> None:
        # Fail the Luhn check: invoice numbers and the like, not cards.
        assert R.text(f"ref {number}") == f"ref {number}"

    def test_emails_become_stable_pseudonyms(self) -> None:
        a = R.text("from Sam@Example.com")
        b = R.text("to sam@example.com")
        assert "example.com" not in a + b
        assert a.split()[-1] == b.split()[-1]
        assert a.split()[-1].startswith("email:")

    def test_pseudonyms_depend_on_the_key(self) -> None:
        other = Redactor(b"x" * 32)
        assert R.pseudonym("email", "a@b.co") != other.pseudonym("email", "a@b.co")

    @pytest.mark.parametrize(
        "phone", ["(416) 555-0100", "416-555-0100", "416.555.0100", "+1 416 555 0100"]
    )
    def test_phone_numbers(self, phone: str) -> None:
        assert R.text(f"call {phone} now") == "call [phone] now"

    @pytest.mark.parametrize("gov_id", ["046 454 286", "046-454-286", "123-45-6789"])
    def test_government_ids(self, gov_id: str) -> None:
        assert R.text(f"id {gov_id}") == "id [gov-id]"

    def test_nine_digit_number_failing_luhn_is_kept(self) -> None:
        assert R.text("part 123 456 789") == "part 123 456 789"

    def test_bearer_and_basic_credentials(self) -> None:
        out = R.text("Authorization: Bearer abc.def.ghi and Basic dXNlcjpwYXNz")
        assert out == "Authorization: Bearer [secret] and Basic [secret]"

    def test_long_random_tokens(self) -> None:
        out = R.text("token rt-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA end")
        assert out == "token [token] end"

    def test_uuids_part_numbers_and_dates_are_kept(self) -> None:
        text = "user 3f2a9c1e-5b7d-4e8a-9c21-7d4e5f6a8b90 part BC-3030 on 2026-12-05"
        assert R.text(text) == text


class TestFields:
    @pytest.mark.parametrize(
        "key",
        [
            "password",
            "refresh_token",
            "access_token",
            "client_secret",
            "Authorization",
            "cookie",
            "api_key",
            "code",
            "totp_code",
            "csrf_token",
            "session",
            "kem_seed",
        ],
    )
    def test_secret_fields_are_hidden_whatever_the_value(self, key: str) -> None:
        assert R.field(key, "anything at all") == "[secret]"

    @pytest.mark.parametrize("key", ["full_name", "display_name", "customer_name", "payee"])
    def test_name_fields_become_pseudonyms(self, key: str) -> None:
        assert R.field(key, "Olive Owner").startswith("name:")

    def test_email_phone_and_address_fields(self) -> None:
        assert R.field("email", "a@b.co").startswith("email:")
        assert R.field("phone", "anything") == "[phone]"
        assert R.field("billing_address", "1 Main St") == "[address]"

    @pytest.mark.parametrize(
        ("ip", "expected"),
        [("203.0.113.77", "203.0.113.0"), ("2001:db8:abcd:12::1", "2001:db8:abcd::")],
    )
    def test_ip_addresses_are_shortened(self, ip: str, expected: str) -> None:
        assert R.field("ip", ip) == expected

    def test_bad_ip_value_is_still_masked(self) -> None:
        assert R.field("ip", "sam@example.com").startswith("email:")

    def test_nested_values(self) -> None:
        out = R.value(
            {"details": {"email": "a@b.co", "items": [{"password": "x"}, "4111111111111111"]}}
        )
        assert out["details"]["email"].startswith("email:")
        assert out["details"]["items"][0] == {"password": "[secret]"}
        assert out["details"]["items"][1] == "[card ****1111]"

    def test_numbers_booleans_and_none_pass_through(self) -> None:
        assert R.value({"status": 200, "ok": True, "x": None, "t": 1.5}) == {
            "status": 200,
            "ok": True,
            "x": None,
            "t": 1.5,
        }

    @pytest.mark.parametrize("plain", [None, 7, 2.5, False])
    def test_plain_values_on_their_own_pass_through(self, plain: object) -> None:
        assert R.value(plain) == plain
        assert R.value([plain]) == [plain]

    def test_other_objects_are_turned_into_masked_text(self) -> None:
        class Thing:
            def __str__(self) -> str:
                return "owner sam@example.com"

        assert R.value(Thing()).startswith("owner email:")

    def test_very_deep_values_are_cut_off(self) -> None:
        deep: object = "x"
        for _ in range(12):
            deep = [deep]
        assert "[too deep]" in json.dumps(R.value(deep))


def capture(name: str = "parttrail.test") -> tuple[logging.Logger, io.StringIO]:
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonFormatter(R))
    logger = logging.getLogger(name)
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    return logger, buffer


class TestFormatter:
    def test_one_json_object_per_line_with_context(self) -> None:
        logger, buffer = capture()
        tokens = (request_id_var.set("req-123456"), tenant_var.set("acme"), user_var.set("u1"))
        try:
            logger.info("audit.login", extra={"email": "sam@example.com", "status": 200})
        finally:
            request_id_var.reset(tokens[0])
            tenant_var.reset(tokens[1])
            user_var.reset(tokens[2])
        line = json.loads(buffer.getvalue())
        assert line["event"] == "audit.login"
        assert line["level"] == "info"
        assert (line["request_id"], line["tenant"], line["user"]) == ("req-123456", "acme", "u1")
        assert line["status"] == 200
        assert line["email"].startswith("email:")
        assert "example.com" not in buffer.getvalue()

    def test_message_text_is_masked(self) -> None:
        logger, buffer = capture()
        logger.warning("card 4111111111111111 declined for sam@example.com")
        out = buffer.getvalue()
        assert "4111111111111111" not in out
        assert "example.com" not in out

    def test_exceptions_are_logged_masked(self) -> None:
        logger, buffer = capture()
        try:
            raise ValueError("bad password for sam@example.com")
        except ValueError:
            logger.exception("failed")
        line = json.loads(buffer.getvalue())
        assert "ValueError" in line["error"]
        assert "example.com" not in line["error"]

    def test_no_context_means_no_context_fields(self) -> None:
        logger, buffer = capture()
        logger.info("startup")
        assert "request_id" not in json.loads(buffer.getvalue())


def test_setup_routes_all_logs_through_masking() -> None:
    setup_logging("INFO", R)
    setup_logging("INFO", R)  # calling twice does not add a second handler
    root = logging.getLogger()
    ours = [h for h in root.handlers if h.get_name() == "parttrail"]
    assert len(ours) == 1
    assert isinstance(ours[0].formatter, JsonFormatter)
    assert logging.getLogger("httpx").level == logging.WARNING
    buffer = io.StringIO()
    ours[0].setStream(buffer)  # type: ignore[attr-defined]
    logging.getLogger("some.library").info("user sam@example.com did a thing")
    assert "example.com" not in buffer.getvalue()
