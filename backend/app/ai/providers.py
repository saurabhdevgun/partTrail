"""Calling each model provider over its own HTTPS API (no SDKs: fewer dependencies to vet).

Every provider gets the same input (a system prompt and a short conversation) and returns the
same Completion. Errors become ProviderError with a message safe to show; the API key and the
provider's raw error body never appear in it.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.ai.catalogue import Provider

TIMEOUT = httpx.Timeout(60.0, connect=10.0)
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504, 529})
MAX_ATTEMPTS = 2

URLS: dict[Provider, str] = {
    "anthropic": "https://api.anthropic.com/v1/messages",
    "openai": "https://api.openai.com/v1/chat/completions",
    "google": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
    "xai": "https://api.x.ai/v1/chat/completions",
}


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class Request:
    model: str
    system: str
    messages: tuple[Message, ...]
    max_tokens: int = 1024
    json: bool = False  # ask for a single JSON object back


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int


class ProviderError(Exception):
    """A model call failed. `message` is safe to show to the person."""

    def __init__(self, kind: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind  # "auth", "rate_limited", "unavailable", "bad_answer", "refused"
        self.message = message
        self.status = status


# ---------------------------------------------------------------------------------------------
# Request bodies and answers, per provider
# ---------------------------------------------------------------------------------------------


def _anthropic(request: Request, key: str) -> tuple[str, dict[str, str], dict[str, Any]]:
    system = request.system
    if request.json:
        system += "\n\nReply with one JSON object and nothing else."
    body = {
        "model": request.model,
        "max_tokens": request.max_tokens,
        "system": system,
        "messages": [{"role": m.role, "content": m.content} for m in request.messages],
    }
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return URLS["anthropic"], headers, body


def _read_anthropic(data: dict[str, Any]) -> Completion:
    blocks = data.get("content")
    text = (
        "".join(
            b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
        if isinstance(blocks, list)
        else ""
    )
    usage = _dict(data.get("usage"))
    return Completion(text, _int(usage.get("input_tokens")), _int(usage.get("output_tokens")))


def _openai_style(
    provider: Provider, request: Request, key: str
) -> tuple[str, dict[str, str], dict[str, Any]]:
    messages = [{"role": "system", "content": request.system}]
    messages += [{"role": m.role, "content": m.content} for m in request.messages]
    body: dict[str, Any] = {"model": request.model, "messages": messages}
    # OpenAI's reasoning models take max_completion_tokens and only the default temperature.
    body["max_completion_tokens" if provider == "openai" else "max_tokens"] = request.max_tokens
    if request.json:
        body["response_format"] = {"type": "json_object"}
    return URLS[provider], {"Authorization": f"Bearer {key}"}, body


def _read_openai_style(data: dict[str, Any]) -> Completion:
    choices = data.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else {}
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    usage = _dict(data.get("usage"))
    return Completion(
        content if isinstance(content, str) else "",
        _int(usage.get("prompt_tokens")),
        _int(usage.get("completion_tokens")),
    )


def _google(request: Request, key: str) -> tuple[str, dict[str, str], dict[str, Any]]:
    config: dict[str, Any] = {"maxOutputTokens": request.max_tokens}
    if request.json:
        config["responseMimeType"] = "application/json"
    body = {
        "systemInstruction": {"parts": [{"text": request.system}]},
        "contents": [
            {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
            for m in request.messages
        ],
        "generationConfig": config,
    }
    return URLS["google"].format(model=request.model), {"x-goog-api-key": key}, body


def _read_google(data: dict[str, Any]) -> Completion:
    candidates = data.get("candidates")
    first = candidates[0] if isinstance(candidates, list) and candidates else {}
    content = first.get("content") if isinstance(first, dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    text = (
        "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        if isinstance(parts, list)
        else ""
    )
    usage = _dict(data.get("usageMetadata"))
    # Thinking tokens are billed as output.
    output = _int(usage.get("candidatesTokenCount")) + _int(usage.get("thoughtsTokenCount"))
    return Completion(text, _int(usage.get("promptTokenCount")), output)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _int(value: Any) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


# ---------------------------------------------------------------------------------------------
# The call
# ---------------------------------------------------------------------------------------------


def build(
    provider: Provider, request: Request, key: str
) -> tuple[str, dict[str, str], dict[str, Any]]:
    if provider == "anthropic":
        return _anthropic(request, key)
    if provider == "google":
        return _google(request, key)
    return _openai_style(provider, request, key)


def read(provider: Provider, data: dict[str, Any]) -> Completion:
    if provider == "anthropic":
        return _read_anthropic(data)
    if provider == "google":
        return _read_google(data)
    return _read_openai_style(data)


def _refusal(provider: Provider, status: int) -> ProviderError:
    if status in (401, 403):
        return ProviderError(
            "auth", "The AI provider refused the key. Check it in Settings.", status
        )
    if status == 429:
        return ProviderError(
            "rate_limited",
            "The AI provider is busy or the key is out of credit. Try again soon.",
            status,
        )
    if status >= 500:
        return ProviderError(
            "unavailable", "The AI provider isn't answering. Try again soon.", status
        )
    return ProviderError(
        "refused", f"The AI provider didn't accept the request ({status}).", status
    )


def _wait(retry_after: str) -> float:
    """Seconds to wait before retrying: what the provider asked for, up to 10."""
    return min(float(retry_after), 10.0) if retry_after.isdigit() else 2.0


def call(
    http: httpx.Client,
    provider: Provider,
    request: Request,
    key: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> Completion:
    url, headers, body = build(provider, request, key)
    headers = {**headers, "Content-Type": "application/json", "Accept": "application/json"}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = http.post(url, headers=headers, json=body, timeout=TIMEOUT)
        except httpx.TimeoutException as exc:
            if attempt < MAX_ATTEMPTS:
                continue
            raise ProviderError("unavailable", "The AI provider took too long to answer.") from exc
        except httpx.HTTPError as exc:
            raise ProviderError("unavailable", "Couldn't reach the AI provider.") from exc
        if response.status_code in RETRY_STATUSES and attempt < MAX_ATTEMPTS:
            sleep(_wait(response.headers.get("retry-after", "")))
            continue
        if response.status_code != 200:
            raise _refusal(provider, response.status_code)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError("bad_answer", "The AI provider sent an unreadable answer.") from exc
        if not isinstance(data, dict):
            raise ProviderError("bad_answer", "The AI provider sent an unreadable answer.")
        return read(provider, data)
    raise AssertionError("unreachable")  # pragma: no cover
