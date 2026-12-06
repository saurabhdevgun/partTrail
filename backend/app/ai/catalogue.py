"""The models a company can choose, and their prices (USD per million tokens).

Prices change often and are used here only to show usage and enforce the monthly cap, never to
bill anyone directly. Checked 2026-12-06; check again before go-live and whenever a provider
announces changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

Provider = Literal["anthropic", "openai", "google", "xai"]
PROVIDERS: tuple[Provider, ...] = ("anthropic", "openai", "google", "xai")

PROVIDER_NAMES: dict[Provider, str] = {
    "anthropic": "Anthropic Claude",
    "openai": "OpenAI",
    "google": "Google Gemini",
    "xai": "xAI Grok",
}


@dataclass(frozen=True)
class Model:
    id: str
    provider: Provider
    label: str
    input_per_million: Decimal
    output_per_million: Decimal


MODELS: tuple[Model, ...] = (
    Model("claude-sonnet-5-5", "anthropic", "Claude Sonnet 5.5", Decimal("2.00"), Decimal("10.00")),
    Model("claude-haiku-5-5", "anthropic", "Claude Haiku 5.5", Decimal("1.00"), Decimal("5.00")),
    Model("gpt-5.4", "openai", "GPT-5.4", Decimal("2.50"), Decimal("15.00")),
    Model("gpt-5.5", "openai", "GPT-5.5", Decimal("5.00"), Decimal("30.00")),
    Model("gemini-3.5-flash", "google", "Gemini 3.5 Flash", Decimal("0.75"), Decimal("4.50")),
    Model("grok-4.3", "xai", "Grok 4.3", Decimal("1.25"), Decimal("2.50")),
)

BY_ID = {model.id: model for model in MODELS}
DEFAULT_MODEL: dict[Provider, str] = {
    "anthropic": "claude-sonnet-5-5",
    "openai": "gpt-5.4",
    "google": "gemini-3.5-flash",
    "xai": "grok-4.3",
}


def cost(model_id: str, input_tokens: int, output_tokens: int) -> Decimal:
    """What a call cost, in US dollars (0 for a model not in the list)."""
    model = BY_ID.get(model_id)
    if model is None:
        return Decimal(0)
    total = (
        model.input_per_million * input_tokens + model.output_per_million * output_tokens
    ) / 1_000_000
    return total.quantize(Decimal("0.000001"))
