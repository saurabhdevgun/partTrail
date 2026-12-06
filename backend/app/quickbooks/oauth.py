"""Talking to Intuit's sign-in service: authorize link, code exchange, refresh, revoke."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.logs import get_logger

log = get_logger("parttrail.intuit")

AUTHORIZE_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"  # noqa: S105 - a URL
REVOKE_URL = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
SCOPE = "com.intuit.quickbooks.accounting"
TIMEOUT = httpx.Timeout(20.0, connect=5.0)


class IntuitAuthError(Exception):
    """Intuit refused the request, e.g. an expired code or a revoked refresh token."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class IntuitUnavailable(Exception):
    """Intuit could not be reached or answered with a server error. Safe to retry later."""


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str
    access_expires_at: datetime
    refresh_expires_at: datetime


class IntuitOAuth:
    def __init__(
        self, http: httpx.Client, client_id: str, client_secret: str, redirect_uri: str
    ) -> None:
        self._http = http
        self._client_id = client_id
        self._client_secret = client_secret
        self.redirect_uri = redirect_uri

    def authorize_url(self, state: str) -> str:
        query = urlencode(
            {
                "client_id": self._client_id,
                "response_type": "code",
                "scope": SCOPE,
                "redirect_uri": self.redirect_uri,
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange_code(self, code: str) -> TokenSet:
        return self._tokens(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri}
        )

    def refresh(self, refresh_token: str) -> TokenSet:
        return self._tokens({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def revoke(self, token: str) -> None:
        self._post(REVOKE_URL, json={"token": token})

    def _tokens(self, form: dict[str, str]) -> TokenSet:
        body = self._post(TOKEN_URL, data=form)
        try:
            now = datetime.now(UTC)
            return TokenSet(
                access_token=str(body["access_token"]),
                refresh_token=str(body["refresh_token"]),
                access_expires_at=now + timedelta(seconds=int(body["expires_in"])),
                refresh_expires_at=now
                + timedelta(seconds=int(body.get("x_refresh_token_expires_in", 100 * 86400))),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise IntuitUnavailable("Intuit sent an unexpected token response") from exc

    def _post(self, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._http.post(
                url,
                auth=(self._client_id, self._client_secret),
                headers={"Accept": "application/json"},
                timeout=TIMEOUT,
                **kwargs,
            )
        except httpx.HTTPError as exc:
            log.warning("intuit.unreachable", extra={"endpoint": url.rsplit("/", 1)[-1]})
            raise IntuitUnavailable("could not reach Intuit") from exc
        log.info(
            "intuit.oauth",
            extra={"endpoint": url.rsplit("/", 1)[-1], "status": response.status_code},
        )
        if response.status_code >= 500:
            raise IntuitUnavailable(f"Intuit answered {response.status_code}")
        if response.status_code >= 400:
            try:
                code = str(response.json().get("error", "rejected"))
            except ValueError:
                code = "rejected"
            raise IntuitAuthError(code)
        if not response.content:
            return {}
        try:
            data = response.json()
        except ValueError as exc:
            raise IntuitUnavailable("Intuit sent a response that is not JSON") from exc
        return data if isinstance(data, dict) else {}
