"""An in-memory stand-in for Intuit's sign-in service and QuickBooks API.

It behaves like the real thing in the ways that matter to us: client authentication, one-time
codes, rotating refresh tokens, revocation, bearer checks, paged queries and error bodies.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

import httpx

from app.quickbooks.oauth import REVOKE_URL, TOKEN_URL

CLIENT_ID = "test-client"
CLIENT_SECRET = "test-secret"  # noqa: S105 - fake
_API = re.compile(r"^/v3/company/(?P<realm>[^/]+)/(?P<rest>.+)$")
_QUERY = re.compile(
    r"SELECT \* FROM (?P<entity>\w+)(?P<all> WHERE Active IN \(true, false\))?"
    r"(?: WHERE Id IN \((?P<ids>[^)]*)\))?"
    r" STARTPOSITION (?P<start>\d+) MAXRESULTS (?P<max>\d+)$"
)


def _updated(record: dict[str, Any]) -> datetime:
    """When a fake record last changed; records from the initial setup count as long ago."""
    stamp = record.get("MetaData", {}).get("LastUpdatedTime")
    return datetime.fromisoformat(stamp) if stamp else datetime(2000, 1, 1, tzinfo=UTC)


def _json(status: int, body: Any = None) -> httpx.Response:
    return httpx.Response(status, json=body if body is not None else {})


def fault(status: int, message: str, detail: str, code: str) -> httpx.Response:
    return _json(
        status,
        {"Fault": {"Error": [{"Message": message, "Detail": detail, "code": code}], "type": "x"}},
    )


_CREATABLE = {
    "purchase": "Purchase",
    "bill": "Bill",
    "invoice": "Invoice",
    "vendor": "Vendor",
    "customer": "Customer",
    "item": "Item",
}
_REQUIRED = {
    "Purchase": ("AccountRef", "PaymentType", "Line"),
    "Bill": ("VendorRef", "Line"),
    "Invoice": ("CustomerRef", "Line"),
    "Vendor": ("DisplayName",),
    "Customer": ("DisplayName",),
    "Item": ("Name", "Type"),
}


class FakeIntuit:
    def __init__(self, redirect_uri: str = "https://parttrail.app/cb") -> None:
        self.redirect_uri = redirect_uri
        self.codes: dict[str, str] = {}
        self.refresh_tokens: dict[str, str] = {}
        self.access_tokens: dict[str, str] = {}
        self.companies: dict[str, dict[str, Any]] = {}
        self.revoked: list[str] = []
        self.requests: list[httpx.Request] = []
        self.api_script: list[httpx.Response | Exception] = []  # next API answers, in order
        self.token_endpoint_down = False
        self.realm = ""  # convenience: the company a test set up
        self.cdc_since: list[datetime] = []  # changedSince of every change-sync call
        self.created: dict[str, dict[str, Any]] = {}  # requestid -> record made (QuickBooks' guard)
        self.writes: list[tuple[str, dict[str, Any]]] = []  # (entity, body) of every new record

    # -- setup --------------------------------------------------------------------------------

    def add_company(
        self, realm: str, name: str, records: dict[str, Iterable[dict[str, Any]]] | None = None
    ) -> None:
        self.companies[realm] = {
            "CompanyName": name,
            "records": {k: list(v) for k, v in (records or {}).items()},
        }

    def change(self, realm: str, entity: str, record: dict[str, Any]) -> None:
        """Create or update a record now, as a QuickBooks user would."""
        stamped = {**record, "MetaData": {"LastUpdatedTime": datetime.now(UTC).isoformat()}}
        records = self.companies[realm]["records"].setdefault(entity, [])
        records[:] = [r for r in records if not (isinstance(r, dict) and r["Id"] == record["Id"])]
        records.append(stamped)

    def delete(self, realm: str, entity: str, qbo_id: str) -> None:
        records = self.companies[realm]["records"].setdefault(entity, [])
        records[:] = [r for r in records if not (isinstance(r, dict) and r.get("Id") == qbo_id)]
        deleted = self.companies[realm].setdefault("deleted", {}).setdefault(entity, [])
        deleted.append((qbo_id, datetime.now(UTC)))

    def issue_code(self, realm: str) -> str:
        code = "code-" + secrets.token_hex(8)
        self.codes[code] = realm
        return code

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def _issue_tokens(self, realm: str) -> httpx.Response:
        access, refresh = "at-" + secrets.token_hex(16), "rt-" + secrets.token_hex(16)
        self.access_tokens[access] = realm
        self.refresh_tokens[refresh] = realm
        return _json(
            200,
            {
                "token_type": "bearer",
                "access_token": access,
                "refresh_token": refresh,
                "expires_in": 3600,
                "x_refresh_token_expires_in": 8726400,
            },
        )

    # -- routing ------------------------------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url).split("?", 1)[0]
        if url == TOKEN_URL:
            return self._token(request)
        if url == REVOKE_URL:
            return self._revoke(request)
        match = _API.match(request.url.path)
        if match:
            return self._api(request, match["realm"], match["rest"])
        return _json(404, {"error": "not_found"})

    def _client_ok(self, request: httpx.Request) -> bool:
        expected = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        return request.headers.get("authorization") == f"Basic {expected}"

    def _token(self, request: httpx.Request) -> httpx.Response:
        if self.token_endpoint_down:
            return httpx.Response(503, text="Service Unavailable")
        if not self._client_ok(request):
            return _json(401, {"error": "invalid_client"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if form.get("grant_type") == "authorization_code":
            realm = self.codes.pop(form.get("code", ""), None)
            if realm is None or form.get("redirect_uri") != self.redirect_uri:
                return _json(400, {"error": "invalid_grant"})
            return self._issue_tokens(realm)
        if form.get("grant_type") == "refresh_token":
            realm = self.refresh_tokens.pop(form.get("refresh_token", ""), None)
            if realm is None:
                return _json(400, {"error": "invalid_grant"})
            return self._issue_tokens(realm)
        return _json(400, {"error": "unsupported_grant_type"})

    def _revoke(self, request: httpx.Request) -> httpx.Response:
        if self.token_endpoint_down:
            return httpx.Response(503, text="Service Unavailable")
        if not self._client_ok(request):
            return _json(401, {"error": "invalid_client"})
        token = json.loads(request.content or b"{}").get("token", "")
        self.revoked.append(token)
        self.refresh_tokens.pop(token, None)
        return httpx.Response(200)

    def _api(self, request: httpx.Request, realm: str, rest: str) -> httpx.Response:
        if self.api_script:
            nxt = self.api_script.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        if self.access_tokens.get(bearer) != realm:
            return fault(401, "AuthenticationFailed", "Token expired", "3200")
        company = self.companies.get(realm)
        if company is None:
            return fault(403, "ApplicationAuthorizationFailed", "Unknown company", "003100")
        if rest == f"companyinfo/{realm}":
            return _json(200, {"CompanyInfo": {"CompanyName": company["CompanyName"]}})
        if rest == "query":
            found = _QUERY.match(request.url.params.get("query", ""))
            if not found:
                return fault(400, "QueryParserError", "Bad query", "4000")
            records = company["records"].get(found["entity"], [])
            if found["ids"] is not None:
                wanted = {i.strip().strip("'") for i in found["ids"].split(",")}
                records = [r for r in records if r.get("Id") in wanted]
            elif not found["all"]:  # like QuickBooks: inactive names only when asked for
                records = [r for r in records if r.get("Active", True) is not False]
            start, size = int(found["start"]), int(found["max"])
            page = records[start - 1 : start - 1 + size]
            body = {"QueryResponse": {found["entity"]: page} if page else {}}
            return _json(200, body)
        if rest == "cdc":
            return self._cdc(company, request.url.params)
        if request.method == "POST" and rest in _CREATABLE:
            return self._create(company, _CREATABLE[rest], request)
        return fault(400, "ValidationFault", "Unsupported in fake", "2000")

    def _create(
        self, company: dict[str, Any], entity: str, request: httpx.Request
    ) -> httpx.Response:
        request_id = request.url.params.get("requestid", "")
        if request_id in self.created:  # a repeat: the record already made, not a new one
            return _json(200, {entity: self.created[request_id], "time": "now"})
        body = json.loads(request.content)
        missing = [k for k in _REQUIRED[entity] if not body.get(k)]
        if missing:
            return fault(400, "ValidationFault", f"Required param missing: {missing[0]}", "2020")
        records = company["records"].setdefault(entity, [])
        new_id = str(9000 + sum(len(v) for v in company["records"].values()))
        record = {**body, "Id": new_id, "SyncToken": "0", "domain": "QBO"}
        if "Line" in body:
            total = round(sum(float(line.get("Amount", 0)) for line in body["Line"]), 2)
            record["TotalAmt"] = total
            if entity in ("Bill", "Invoice"):
                record["Balance"] = total
        record["MetaData"] = {"LastUpdatedTime": datetime.now(UTC).isoformat()}
        records.append(record)
        self._move_stock(company, entity, body)
        self.created[request_id] = record
        self.writes.append((entity, body))
        return _json(200, {entity: record, "time": "now"})

    @staticmethod
    def _move_stock(company: dict[str, Any], entity: str, body: dict[str, Any]) -> None:
        """Like QuickBooks: selling an inventory part lowers its count, buying one raises it."""
        detail, sign = {"Invoice": ("SalesItemLineDetail", -1),
                        "Bill": ("ItemBasedExpenseLineDetail", 1)}.get(entity, ("", 0))  # fmt: skip
        items = {r["Id"]: r for r in company["records"].get("Item", [])}
        for line in body.get("Line", []):
            ref = (line.get(detail) or {}).get("ItemRef", {}).get("value")
            item = items.get(ref)
            if item is None or not item.get("TrackQtyOnHand"):
                continue
            qty = float((line.get(detail) or {}).get("Qty", 0))
            item["QtyOnHand"] = float(item.get("QtyOnHand", 0)) + sign * qty
            item["SyncToken"] = str(int(item.get("SyncToken", "0")) + 1)
            item["MetaData"] = {"LastUpdatedTime": datetime.now(UTC).isoformat()}

    def _cdc(self, company: dict[str, Any], params: Any) -> httpx.Response:
        since = datetime.fromisoformat(params["changedSince"])
        self.cdc_since.append(since)
        blocks = []
        for entity in params["entities"].split(","):
            changed: list[dict[str, Any]] = [
                r
                for r in company["records"].get(entity, [])
                if isinstance(r, dict) and _updated(r) >= since
            ]
            changed += [
                {
                    "domain": "QBO",
                    "status": "Deleted",
                    "Id": qbo_id,
                    "MetaData": {"LastUpdatedTime": when.isoformat()},
                }
                for qbo_id, when in company.get("deleted", {}).get(entity, [])
                if when >= since
            ]
            blocks.append({entity: changed, "startPosition": 1, "maxResults": len(changed)})
        return _json(200, {"CDCResponse": [{"QueryResponse": blocks}]})
