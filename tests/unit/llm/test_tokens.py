"""LH-126, LH-129: the one token estimate the Fixer and the client share."""

from __future__ import annotations

from lineageheal.llm.tokens import OUTPUT_RESERVE_TOKENS, estimate_request_tokens, estimate_tokens
from lineageheal.llm.types import LLMRequest


def test_text_is_estimated_at_three_and_a_half_characters_a_token_rounded_up() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("x" * 7) == 2
    assert estimate_tokens("x" * 8) == 3


def test_the_refused_fixer_request_is_not_underestimated() -> None:
    # About 33,500 characters were 8,179 tokens to Groq (LH-126).
    assert estimate_tokens("x" * 33_500) > 8_179


def test_a_request_counts_its_prompts_and_a_reply_it_did_not_cap() -> None:
    request = LLMRequest(prompt="x" * 35, system="y" * 7)

    assert estimate_request_tokens(request) == 10 + 2 + OUTPUT_RESERVE_TOKENS


def test_a_capped_reply_counts_its_cap() -> None:
    assert estimate_request_tokens(LLMRequest(prompt="x" * 35, max_output_tokens=200)) == 210
