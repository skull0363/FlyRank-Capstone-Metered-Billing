"""Pinned pricing tests. If a constant in app/pricing.py changes, these fail
on purpose: price changes must be deliberate (and get a new PRICING_VERSION)."""
import pytest

from app.pricing import (PICO_USD_PER_API_CALL, PICO_USD_PER_TOKEN, TokenUsage,
                         billable_token_quantity, format_usd, pico_usd_to_cents,
                         token_cost_pico_usd)


def test_constants_are_pinned():
    assert PICO_USD_PER_TOKEN == {"input": 1_500_000, "cached_input": 375_000, "output": 6_000_000}
    assert PICO_USD_PER_API_CALL == 100_000_000


def test_pinned_mixed_request_total():
    # 1200 input of which 800 cached, 450 output of which 150 reasoning
    u = TokenUsage(input_tokens=1200, cached_input_tokens=800, output_tokens=450, reasoning_tokens=150)
    # fresh 400 * 1.5M + cached 800 * 375k + output 450 * 6M
    assert token_cost_pico_usd(u) == 600_000_000 + 300_000_000 + 2_700_000_000
    assert format_usd(token_cost_pico_usd(u)) == "$0.003600"


def test_cached_input_is_cheaper_than_fresh_input():
    fresh = token_cost_pico_usd(TokenUsage(input_tokens=1000))
    cached = token_cost_pico_usd(TokenUsage(input_tokens=1000, cached_input_tokens=1000))
    assert cached * 4 == fresh


def test_reasoning_tokens_priced_as_output():
    visible = token_cost_pico_usd(TokenUsage(output_tokens=1000))
    reasoning = token_cost_pico_usd(TokenUsage(output_tokens=1000, reasoning_tokens=1000))
    assert visible == reasoning


def test_categories_are_not_double_counted():
    u = TokenUsage(input_tokens=1000, cached_input_tokens=1000, output_tokens=1000, reasoning_tokens=1000)
    assert billable_token_quantity(u) == 2000  # not 4000


def test_one_million_input_tokens_cost_one_dollar_fifty():
    assert format_usd(token_cost_pico_usd(TokenUsage(input_tokens=1_000_000))) == "$1.500000"


def test_rounding_happens_once_at_the_end():
    # 3 tiny events: each is 1/3 of a hundred-thousandth of a cent...
    one = token_cost_pico_usd(TokenUsage(cached_input_tokens=1, input_tokens=1))  # 375,000 pico
    assert one * 3 == 1_125_000      # exact sum, nothing lost
    assert pico_usd_to_cents(0) == 0
    assert pico_usd_to_cents(5 * 10**9) == 1   # half a cent rounds up
    assert pico_usd_to_cents(5 * 10**9 - 1) == 0


@pytest.mark.parametrize("bad", [
    dict(input_tokens=-1),
    dict(input_tokens=10, cached_input_tokens=11),
    dict(output_tokens=10, reasoning_tokens=11),
])
def test_invalid_usage_cannot_be_constructed(bad):
    with pytest.raises(ValueError):
        TokenUsage(**bad)


def test_usage_endpoint_cost_matches_pinned_math(client, tenant):
    _, auth = tenant
    body = {"tokens": {"input_tokens": 1200, "cached_input_tokens": 800,
                       "output_tokens": 450, "reasoning_tokens": 150}}
    client.post("/generate", json=body, headers={**auth, "Idempotency-Key": "t1"})
    client.post("/generate", json={}, headers={**auth, "Idempotency-Key": "c1"})
    usage = client.get("/usage", headers=auth).json()
    assert usage["cost"]["pico_usd"] == 3_600_000_000 + 100_000_000
    assert usage["tokens"]["used"] == 1650
    assert usage["api_calls"]["used"] == 1