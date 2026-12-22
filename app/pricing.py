"""Pinned prices and integer money math.

Unit: pico-USD (1e-12 USD). Chosen so every price below is an exact integer
per single token, so costs never need dividing (and never need rounding)
until we display or invoice them.

Token convention (matches OpenAI-style usage objects):
  input_tokens  = ALL input tokens, cached ones included
  output_tokens = ALL output tokens, reasoning ones included
so cached_input_tokens <= input_tokens and reasoning_tokens <= output_tokens.
"""
from dataclasses import dataclass

PRICING_VERSION = "2026-12-01"

PICO_USD_PER_USD = 10**12
PICO_USD_PER_CENT = 10**10

# $1.50 per 1M fresh input tokens  -> 1.5e-6 USD/token -> 1,500,000 pico-USD/token
PICO_USD_PER_TOKEN = {
    "input": 1_500_000,        # $1.50 / 1M tokens
    "cached_input": 375_000,   # $0.375 / 1M tokens (25% of fresh input)
    "output": 6_000_000,       # $6.00 / 1M tokens (reasoning billed here too)
}
PICO_USD_PER_API_CALL = 100_000_000  # $0.0001 per call


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    def __post_init__(self):
        if min(self.input_tokens, self.cached_input_tokens,
               self.output_tokens, self.reasoning_tokens) < 0:
            raise ValueError("token counts cannot be negative")
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError("cached_input_tokens is part of input_tokens, so it cannot exceed it")
        if self.reasoning_tokens > self.output_tokens:
            raise ValueError("reasoning_tokens is part of output_tokens, so it cannot exceed it")


def token_cost_pico_usd(u: TokenUsage) -> int:
    fresh_input = u.input_tokens - u.cached_input_tokens
    return (fresh_input * PICO_USD_PER_TOKEN["input"]
            + u.cached_input_tokens * PICO_USD_PER_TOKEN["cached_input"]
            + u.output_tokens * PICO_USD_PER_TOKEN["output"])


def billable_token_quantity(u: TokenUsage) -> int:
    """Tokens counted against the quota: every token processed, once."""
    return u.input_tokens + u.output_tokens


def pico_usd_to_cents(pico_usd: int) -> int:
    """Round half-up to whole cents. Used once, at invoice time."""
    return (pico_usd + PICO_USD_PER_CENT // 2) // PICO_USD_PER_CENT


def format_usd(pico_usd: int, decimals: int = 6) -> str:
    """Display only. Pure integer math, so no float ever touches money."""
    unit = 10 ** (12 - decimals)
    rounded = (pico_usd + unit // 2) // unit
    whole, frac = divmod(rounded, 10**decimals)
    return f"${whole}.{frac:0{decimals}d}"