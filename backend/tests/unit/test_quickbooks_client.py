"""The QuickBooks API client and Intuit sign-in calls, against the fake Intuit."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

if not os.environ.get("CI"):
    pytest.importorskip("httpx", reason="httpx not installed")

import httpx  # noqa: E402

from app.quickbooks.client import QboApiError, QboClient, RateLimiter  # noqa: E402
from app.quickbooks.oauth import (  # noqa: E402
    IntuitAuthError,
    IntuitOAuth,
    IntuitUnavailable,
)
from tests.fake_intuit import CLIENT_ID, CLIENT_SECRET, FakeIntuit, fault  # noqa: E402

pytestmark = pytest.mark.unit

REALM = "9130350000000001"


class NoWait(RateLimiter):
    def __init__(self) -> None:
        super().__init__(clock=lambda: 0.0, sleep=lambda _s: None)

    def wait(self) -> None:
        return None


@pytest.fixture
def fake() -> FakeIntuit:
    f = FakeIntuit()
    f.add_company(
        REALM,
        "Sandbox Trucks",
        {"Item": [{"Id": str(i), "Name": f"Part {i}"} for i in range(1, 2501)]},
    )
    return f


@pytest.fixture
def oauth(fake: FakeIntuit) -> IntuitOAuth:
    return IntuitOAuth(fake.client(), CLIENT_ID, CLIENT_SECRET, fake.redirect_uri)


def connected(fake: FakeIntuit, oauth: IntuitOAuth) -> tuple[QboClient, list[float], list[bool]]:
    tokens = oauth.exchange_code(fake.issue_code(REALM))
    slept: list[float] = []
    forced: list[bool] = []
    current = {"token": tokens.access_token, "refresh": tokens.refresh_token}

    def provider(force: bool) -> str:
        forced.append(force)
        if force:
            new = oauth.refresh(current["refresh"])
            current.update(token=new.access_token, refresh=new.refresh_token)
        return current["token"]

    client = QboClient(
        fake.client(), "sandbox", REALM, provider, limiter=NoWait(), sleep=slept.append
    )
    return client, slept, forced


# ---------------------------------------------------------------------------------------------
# Sign-in calls
# ---------------------------------------------------------------------------------------------


class TestOAuth:
    def test_authorize_url(self, oauth: IntuitOAuth) -> None:
        url = httpx.URL(oauth.authorize_url("acme.xyz"))
        assert url.host == "appcenter.intuit.com"
        assert url.params["client_id"] == CLIENT_ID
        assert url.params["scope"] == "com.intuit.quickbooks.accounting"
        assert url.params["state"] == "acme.xyz"
        assert url.params["redirect_uri"] == "https://parttrail.app/cb"
        assert url.params["response_type"] == "code"

    def test_code_exchange(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        before = datetime.now(UTC)
        tokens = oauth.exchange_code(fake.issue_code(REALM))
        assert tokens.access_token.startswith("at-")
        assert tokens.refresh_token.startswith("rt-")
        assert before + timedelta(minutes=59) < tokens.access_expires_at
        assert tokens.refresh_expires_at > before + timedelta(days=99)

    def test_code_works_once(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        code = fake.issue_code(REALM)
        oauth.exchange_code(code)
        with pytest.raises(IntuitAuthError) as err:
            oauth.exchange_code(code)
        assert err.value.code == "invalid_grant"

    def test_refresh_rotates_the_refresh_token(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        first = oauth.exchange_code(fake.issue_code(REALM))
        second = oauth.refresh(first.refresh_token)
        assert second.refresh_token != first.refresh_token
        with pytest.raises(IntuitAuthError):
            oauth.refresh(first.refresh_token)

    def test_wrong_client_secret(self, fake: FakeIntuit) -> None:
        bad = IntuitOAuth(fake.client(), CLIENT_ID, "wrong", fake.redirect_uri)
        with pytest.raises(IntuitAuthError) as err:
            bad.exchange_code(fake.issue_code(REALM))
        assert err.value.code == "invalid_client"

    def test_revoke(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        tokens = oauth.exchange_code(fake.issue_code(REALM))
        oauth.revoke(tokens.refresh_token)
        assert fake.revoked == [tokens.refresh_token]
        with pytest.raises(IntuitAuthError):
            oauth.refresh(tokens.refresh_token)

    def test_intuit_down(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        fake.token_endpoint_down = True
        with pytest.raises(IntuitUnavailable):
            oauth.exchange_code(fake.issue_code(REALM))

    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (httpx.Response(200, text="<html>"), IntuitUnavailable),
            (httpx.Response(200, json={"access_token": "x"}), IntuitUnavailable),
            (httpx.Response(200, json=["not", "an", "object"]), IntuitUnavailable),
            (httpx.Response(400, text="oops"), IntuitAuthError),
        ],
    )
    def test_odd_responses(self, response: httpx.Response, error: type[Exception]) -> None:
        client = httpx.Client(transport=httpx.MockTransport(lambda _r: response))
        with pytest.raises(error):
            IntuitOAuth(client, "a", "b", "c").refresh("x")

    def test_network_failure(self) -> None:
        def boom(_r: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route")

        client = httpx.Client(transport=httpx.MockTransport(boom))
        with pytest.raises(IntuitUnavailable):
            IntuitOAuth(client, "a", "b", "c").refresh("x")


# ---------------------------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------------------------


class TestClient:
    def test_company_info_and_request_shape(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        assert client.company_info()["CompanyName"] == "Sandbox Trucks"
        request = fake.requests[-1]
        assert request.url.host == "sandbox-quickbooks.api.intuit.com"
        assert request.url.params["minorversion"] == "75"
        assert request.headers["authorization"].startswith("Bearer at-")
        assert client.calls["read"] == 1

    def test_query_all_reads_every_page(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        items = list(client.query_all("Item"))
        assert len(items) == 2500
        assert items[0]["Name"] == "Part 1"
        assert items[-1]["Name"] == "Part 2500"
        assert client.calls["read"] == 3

    def test_inactive_records_only_when_asked(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        fake.companies[REALM]["records"]["Customer"] = [
            {"Id": "1", "DisplayName": "Open", "Active": True},
            {"Id": "2", "DisplayName": "Closed", "Active": False},
        ]
        assert [c["Id"] for c in client.query_all("Customer")] == ["1"]
        assert [c["Id"] for c in client.query_all("Customer", include_inactive=True)] == ["1", "2"]
        assert "WHERE Active IN (true, false)" in fake.requests[-1].url.params["query"]

    def test_empty_entity(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        assert list(client.query_all("Vendor")) == []

    @pytest.mark.parametrize("entity", ["Item; DROP", "Item WHERE 1=1", ""])
    def test_entity_names_are_checked(
        self, fake: FakeIntuit, oauth: IntuitOAuth, entity: str
    ) -> None:
        client, _, _ = connected(fake, oauth)
        with pytest.raises(ValueError):
            list(client.query_all(entity))

    def test_rate_limit_waits_as_told_then_succeeds(
        self, fake: FakeIntuit, oauth: IntuitOAuth
    ) -> None:
        client, slept, _ = connected(fake, oauth)
        fake.api_script = [httpx.Response(429, headers={"Retry-After": "7"})]
        assert client.company_info()["CompanyName"] == "Sandbox Trucks"
        assert slept == [7.0]

    def test_server_errors_back_off_then_succeed(
        self, fake: FakeIntuit, oauth: IntuitOAuth
    ) -> None:
        client, slept, _ = connected(fake, oauth)
        fake.api_script = [httpx.Response(500), httpx.Response(503)]
        client.company_info()
        assert slept == [1.0, 2.0]

    def test_gives_up_after_too_many_rate_limits(
        self, fake: FakeIntuit, oauth: IntuitOAuth
    ) -> None:
        client, slept, _ = connected(fake, oauth)
        fake.api_script = [httpx.Response(429, headers={"Retry-After": "x"})] * 5
        with pytest.raises(QboApiError) as err:
            client.company_info()
        assert err.value.status == 429
        assert slept == [1.0, 2.0, 4.0, 8.0]

    def test_expired_token_is_refreshed_once(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, forced = connected(fake, oauth)
        fake.access_tokens.clear()  # every access token now looks expired
        assert client.company_info()["CompanyName"] == "Sandbox Trucks"
        assert forced == [False, True]

    def test_second_401_is_an_error(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, forced = connected(fake, oauth)
        fake.api_script = [
            fault(401, "AuthenticationFailed", "Token expired", "3200"),
            fault(401, "AuthenticationFailed", "Token revoked", "3200"),
        ]
        with pytest.raises(QboApiError) as err:
            client.company_info()
        assert err.value.status == 401
        assert err.value.message == "Token revoked"
        assert forced == [False, True]

    def test_401_on_the_last_attempt_is_an_error(
        self, fake: FakeIntuit, oauth: IntuitOAuth
    ) -> None:
        client, _, _ = connected(fake, oauth)
        client._max_attempts = 1  # noqa: SLF001 - the refresh uses up the only attempt
        fake.api_script = [fault(401, "AuthenticationFailed", "Token expired", "3200")]
        with pytest.raises(QboApiError) as err:
            client.company_info()
        assert err.value.status == 401

    def test_network_errors_retry_then_fail(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, slept, _ = connected(fake, oauth)
        fake.api_script = [httpx.ConnectError("down")] * 5
        with pytest.raises(QboApiError) as err:
            client.company_info()
        assert err.value.status == 0
        assert len(slept) == 4

    def test_fault_message_is_readable(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        fake.api_script = [fault(400, "ValidationFault", "Duplicate Name Exists", "6240")]
        with pytest.raises(QboApiError) as err:
            client.company_info()
        assert (err.value.status, err.value.code, err.value.message) == (
            400,
            "6240",
            "Duplicate Name Exists",
        )

    @pytest.mark.parametrize(
        "response",
        [
            httpx.Response(403, text="<html>Forbidden</html>"),
            httpx.Response(400, json={"Fault": {"Error": []}}),
            httpx.Response(400, json={"Fault": {"Error": [{"code": None}]}}),
        ],
    )
    def test_unreadable_errors_still_explain_the_status(
        self, fake: FakeIntuit, oauth: IntuitOAuth, response: httpx.Response
    ) -> None:
        client, _, _ = connected(fake, oauth)
        fake.api_script = [response]
        with pytest.raises(QboApiError) as err:
            client.company_info()
        assert err.value.status == response.status_code
        assert err.value.message

    @pytest.mark.parametrize(
        "body", [[1, 2], {"QueryResponse": "odd"}, {"QueryResponse": {"maxResults": 0}}]
    )
    def test_odd_query_bodies_mean_no_records(
        self, fake: FakeIntuit, oauth: IntuitOAuth, body: object
    ) -> None:
        client, _, _ = connected(fake, oauth)
        fake.api_script = [httpx.Response(200, json=body)]
        assert client.query("SELECT * FROM Item") == []

    def test_company_info_missing(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        fake.api_script = [httpx.Response(200, json={"CompanyInfo": "odd"})]
        assert client.company_info() == {}

    def test_production_host(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"CompanyInfo": {}})

        http = httpx.Client(transport=httpx.MockTransport(handler))
        QboClient(http, "production", REALM, lambda _f: "t", limiter=NoWait()).company_info()
        assert seen[0].url.host == "quickbooks.api.intuit.com"


class TestChanges:
    def test_changed_and_deleted_records(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        fake.companies[REALM]["records"]["Customer"] = [{"Id": "1", "DisplayName": "Old"}]
        before = datetime.now(UTC) - timedelta(seconds=1)
        fake.change(REALM, "Customer", {"Id": "2", "DisplayName": "New"})
        fake.delete(REALM, "Invoice", "77")

        found = client.changes(["Customer", "Invoice", "Bill"], before)

        assert [c["Id"] for c in found["Customer"]] == ["2"]
        assert found["Invoice"] == [
            {
                "domain": "QBO",
                "status": "Deleted",
                "Id": "77",
                "MetaData": found["Invoice"][0]["MetaData"],
            }
        ]
        assert found["Bill"] == []
        request = fake.requests[-1]
        assert request.url.path.endswith("/cdc")
        assert request.url.params["entities"] == "Customer,Invoice,Bill"
        assert fake.cdc_since == [before.replace(microsecond=0)]

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"CDCResponse": "x"},
            {"CDCResponse": ["x", {"QueryResponse": "x"}]},
            {"CDCResponse": [{"QueryResponse": ["x", {"Customer": "x", "maxResults": 1}]}]},
        ],
    )
    def test_odd_answers(self, fake: FakeIntuit, oauth: IntuitOAuth, body: object) -> None:
        client, _, _ = connected(fake, oauth)
        fake.api_script = [httpx.Response(200, json=body)]
        assert client.changes(["Customer"], datetime.now(UTC)) == {}

    def test_records_that_are_not_objects_are_dropped(
        self, fake: FakeIntuit, oauth: IntuitOAuth
    ) -> None:
        client, _, _ = connected(fake, oauth)
        body = {"CDCResponse": [{"QueryResponse": [{"Item": [{"Id": "1"}, "x"]}]}]}
        fake.api_script = [httpx.Response(200, json=body)]
        assert client.changes(["Item"], datetime.now(UTC)) == {"Item": [{"Id": "1"}]}

    def test_checks_its_arguments(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        with pytest.raises(ValueError, match="entity"):
            client.changes(["Customer; DROP"], datetime.now(UTC))
        with pytest.raises(ValueError, match="time zone"):
            client.changes(["Customer"], datetime(2026, 12, 1))


class TestRateLimiter:
    def test_spaces_calls_evenly(self) -> None:
        now = [0.0]
        slept: list[float] = []

        def sleep(s: float) -> None:
            slept.append(round(s, 3))
            now[0] += s

        limiter = RateLimiter(per_minute=600, clock=lambda: now[0], sleep=sleep)
        for _ in range(4):
            limiter.wait()
        assert slept == [0.1, 0.1, 0.1]

    def test_no_wait_after_a_quiet_spell(self) -> None:
        now = [0.0]
        slept: list[float] = []
        limiter = RateLimiter(per_minute=60, clock=lambda: now[0], sleep=slept.append)
        limiter.wait()
        now[0] = 5.0
        limiter.wait()
        assert slept == []


# ---------------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------------


class TestCreate:
    def test_a_repeated_request_id_returns_the_same_record(
        self, fake: FakeIntuit, oauth: IntuitOAuth
    ) -> None:
        client, _, _ = connected(fake, oauth)
        first = client.create("Vendor", {"DisplayName": "Axle World"}, "req-1")
        again = client.create("Vendor", {"DisplayName": "Axle World"}, "req-1")
        other = client.create("Vendor", {"DisplayName": "Axle World 2"}, "req-2")
        assert first == again and first["Id"] != other["Id"]
        assert len(fake.writes) == 2 and client.calls["write"] == 3
        posted = [r for r in fake.requests if "requestid" in r.url.params]
        assert posted[0].url.params["requestid"] == "req-1"
        assert posted[0].url.path.endswith("/vendor")

    def test_a_retry_after_a_server_error_is_safe(
        self, fake: FakeIntuit, oauth: IntuitOAuth
    ) -> None:
        client, slept, _ = connected(fake, oauth)
        fake.api_script = [httpx.Response(503)]
        made = client.create("Customer", {"DisplayName": "Lakehead"}, "req-3")
        assert made["DisplayName"] == "Lakehead" and slept == [1.0]
        assert len(fake.writes) == 1

    def test_refusals_are_explained(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        with pytest.raises(QboApiError, match="Required param missing: VendorRef"):
            client.create("Bill", {"Line": [{"Amount": 1}]}, "req-4")

    def test_an_answer_without_the_record(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        fake.api_script = [httpx.Response(200, json={"time": "now"})]
        with pytest.raises(QboApiError, match="didn't return the new Item"):
            client.create("Item", {"Name": "X", "Type": "Service"}, "req-5")


class TestItems:
    def test_reads_just_these_items(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        found = client.items(["12", "7", "12"])
        assert sorted(r["Id"] for r in found) == ["12", "7"]
        query = fake.requests[-1].url.params["query"]
        assert query == "SELECT * FROM Item WHERE Id IN ('12', '7') STARTPOSITION 1 MAXRESULTS 2"

    def test_nothing_asked_nothing_sent(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        before = len(fake.requests)
        assert client.items([]) == []
        assert len(fake.requests) == before

    def test_only_digits_reach_the_query(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        with pytest.raises(ValueError, match="digits"):
            client.items(["1') OR ('1'='1"])

    def test_reads_back_any_record_by_id(self, fake: FakeIntuit, oauth: IntuitOAuth) -> None:
        client, _, _ = connected(fake, oauth)
        client.records("Invoice", ["9001"])
        query = fake.requests[-1].url.params["query"]
        assert query == "SELECT * FROM Invoice WHERE Id IN ('9001') STARTPOSITION 1 MAXRESULTS 1"
        with pytest.raises(ValueError, match="entity"):
            client.records("Invoice; DROP", ["1"])
