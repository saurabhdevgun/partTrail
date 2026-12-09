"""QuickBooks Online Accounting API client.

- Stays under Intuit's limit of 500 requests a minute per company (we aim for 450).
- Retries rate-limit (429) and server errors with backoff, honouring Retry-After.
- On 401 it asks for a fresh access token once, then gives up.
- Counts every call, because Intuit meters read ("CorePlus") calls.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import httpx

from app.core.logs import get_logger

BASE_URLS = {
    "sandbox": "https://sandbox-quickbooks.api.intuit.com",
    "production": "https://quickbooks.api.intuit.com",
}
MINOR_VERSION = "75"
PAGE_SIZE = 1000  # Intuit's maximum per query
TIMEOUT = httpx.Timeout(30.0, connect=5.0)
_ENTITY_RE = re.compile(r"^[A-Za-z]+$")

log = get_logger("parttrail.quickbooks")

# A token provider returns a valid access token. force=True means "refresh it now".
TokenProvider = Callable[[bool], str]


class QboApiError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class RateLimiter:
    """Spaces calls evenly so a burst never goes over the per-minute limit."""

    def __init__(
        self,
        per_minute: int = 450,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._interval = 60.0 / per_minute
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            if self._next > now:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self._interval


class QboClient:
    def __init__(
        self,
        http: httpx.Client,
        environment: str,
        realm_id: str,
        token: TokenProvider,
        *,
        limiter: RateLimiter | None = None,
        max_attempts: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = http
        self._base = f"{BASE_URLS[environment]}/v3/company/{realm_id}"
        self.realm_id = realm_id
        self._token = token
        self._limiter = limiter or RateLimiter()
        self._max_attempts = max_attempts
        self._sleep = sleep
        self.calls: Counter[str] = Counter()

    # -- public API --------------------------------------------------------------------------

    def company_info(self) -> dict[str, Any]:
        body = self._get(f"/companyinfo/{self.realm_id}", {})
        info = body.get("CompanyInfo", {})
        return info if isinstance(info, dict) else {}

    def query(self, statement: str, start: int = 1, max_results: int = PAGE_SIZE) -> list[Any]:
        """One page of a QuickBooks query. Returns the list of records (possibly empty)."""
        body = self._get(
            "/query", {"query": f"{statement} STARTPOSITION {start} MAXRESULTS {max_results}"}
        )
        response = body.get("QueryResponse", {})
        if not isinstance(response, dict):
            return []
        for value in response.values():
            if isinstance(value, list):
                return value
        return []

    def items(self, ids: list[str]) -> list[dict[str, Any]]:
        """The current records of these items, for their stock counts after a sale or purchase."""
        return self.records("Item", ids)

    def records(self, entity: str, ids: list[str]) -> list[dict[str, Any]]:
        """The stored records of one type by id: e.g. to read back what was just written."""
        if not _ENTITY_RE.match(entity):
            raise ValueError(f"not a QuickBooks entity name: {entity!r}")
        wanted = sorted(set(ids))
        if not wanted:
            return []
        if not all(i.isdigit() for i in wanted):
            raise ValueError("QuickBooks ids are digits")
        listed = ", ".join(f"'{i}'" for i in wanted)
        # QuickBooks' query language; the name is checked above and the ids are digits only.
        statement = f"SELECT * FROM {entity} WHERE Id IN ({listed})"  # noqa: S608
        found = self.query(statement, max_results=len(wanted))
        return [r for r in found if isinstance(r, dict)]

    def changes(self, entities: list[str], since: datetime) -> dict[str, list[dict[str, Any]]]:
        """Records of these types changed since a moment (change data capture, CDC).

        Returns full records, and {"status": "Deleted", "Id": ...} for deleted ones. QuickBooks
        keeps 30 days of changes and returns at most 1,000 records per call.
        """
        for entity in entities:
            if not _ENTITY_RE.match(entity):
                raise ValueError(f"not a QuickBooks entity name: {entity!r}")
        if since.tzinfo is None:
            raise ValueError("since must include a time zone")
        body = self._get(
            "/cdc",
            {"entities": ",".join(entities), "changedSince": since.isoformat(timespec="seconds")},
        )
        found: dict[str, list[dict[str, Any]]] = {}
        blocks = body.get("CDCResponse")
        for block in blocks if isinstance(blocks, list) else []:
            responses = block.get("QueryResponse") if isinstance(block, dict) else None
            for response in responses if isinstance(responses, list) else []:
                if not isinstance(response, dict):
                    continue
                for name, records in response.items():
                    if isinstance(records, list):
                        found.setdefault(name, []).extend(r for r in records if isinstance(r, dict))
        return found

    def query_all(self, entity: str, *, include_inactive: bool = False) -> Iterator[dict[str, Any]]:
        """Every record of an entity type, page by page.

        QuickBooks leaves inactive (deleted) names out unless asked, so the import asks for them:
        old invoices still point at customers and parts that were later made inactive.
        """
        if not _ENTITY_RE.match(entity):
            raise ValueError(f"not a QuickBooks entity name: {entity!r}")
        # QuickBooks' own query language, not SQL; the entity name is checked above.
        statement = f"SELECT * FROM {entity}"  # noqa: S608
        if include_inactive:
            statement += " WHERE Active IN (true, false)"
        start = 1
        while True:
            page = self.query(statement, start)
            yield from page
            if len(page) < PAGE_SIZE:
                return
            start += PAGE_SIZE

    def create(self, entity: str, body: dict[str, Any], request_id: str) -> dict[str, Any]:
        """Create a record (Purchase, Bill, Invoice, Vendor, Customer, Item...).

        request_id is QuickBooks' guard against doubles: sending the same id again returns the
        record already made instead of a new one, so a retry after a timeout is safe."""
        answer = self._send("POST", f"/{entity.lower()}", {"requestid": request_id}, json_body=body)
        record = answer.get(entity)
        if not isinstance(record, dict) or not record.get("Id"):
            raise QboApiError(200, f"QuickBooks didn't return the new {entity}.")
        return record

    # -- transport ---------------------------------------------------------------------------

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        return self._send("GET", path, params)

    def _send(
        self,
        method: str,
        path: str,
        params: dict[str, str],
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        refreshed = False
        token = self._token(False)
        for attempt in range(1, self._max_attempts + 1):
            self._limiter.wait()
            self.calls["write" if method == "POST" else "read"] += 1
            started = time.perf_counter()
            try:
                response = self._http.request(
                    method,
                    self._base + path,
                    params={**params, "minorversion": MINOR_VERSION},
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    json=json_body,
                    timeout=TIMEOUT,
                )
            except httpx.HTTPError as exc:
                log.warning("quickbooks.unreachable", extra={"path": path, "attempt": attempt})
                if attempt == self._max_attempts:
                    raise QboApiError(0, "Could not reach QuickBooks.") from exc
                self._sleep(_backoff(attempt))
                continue
            log.info(
                "quickbooks.call",
                extra={
                    "path": path,
                    "status": response.status_code,
                    "attempt": attempt,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "intuit_tid": response.headers.get("intuit_tid"),
                },
            )

            if response.status_code == 200:
                data = response.json()
                return data if isinstance(data, dict) else {}
            if response.status_code == 401 and not refreshed:
                refreshed = True
                token = self._token(True)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt == self._max_attempts:
                    break
                self._sleep(_retry_after(response) or _backoff(attempt))
                continue
            raise _fault(response)
        raise _fault(response)


def _backoff(attempt: int) -> float:
    return float(min(60, 2 ** (attempt - 1)))


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    try:
        return min(120.0, float(value)) if value else None
    except ValueError:
        return None


def _fault(response: httpx.Response) -> QboApiError:
    """Turn Intuit's error body into a readable error."""
    try:
        errors = response.json()["Fault"]["Error"]
        first = errors[0]
        return QboApiError(
            response.status_code,
            str(first.get("Detail") or first.get("Message") or "QuickBooks refused the request."),
            str(first.get("code")) if first.get("code") is not None else None,
        )
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return QboApiError(response.status_code, f"QuickBooks answered {response.status_code}.")
