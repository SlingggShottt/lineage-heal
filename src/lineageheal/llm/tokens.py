"""Estimating what a request costs in tokens, without a tokenizer (LH-126, LH-129).

Each provider counts tokens with its own tokenizer, and none is shared by every provider the
client can use, so budgets are estimated from characters. The Fixer request Groq refused on 30
November held about 4.1 characters per token (dbt SQL and YAML); 3.5 errs towards trimming or
waiting a little early rather than sending a request that is refused.
"""

from __future__ import annotations

import math

from lineageheal.llm.types import LLMRequest

CHARACTERS_PER_TOKEN = 3.5
# The reply's size is unknown before it arrives. A free tier counts it against the same minute, so
# a request that does not cap its reply is assumed to want this many tokens back; a Fixer reply
# (a whole SQL file and a rationale) has been well under it.
OUTPUT_RESERVE_TOKENS = 1000


def estimate_tokens(text: str) -> int:
    """Tokens `text` is likely to cost, rounded up."""
    return math.ceil(len(text) / CHARACTERS_PER_TOKEN)


def estimate_request_tokens(request: LLMRequest) -> int:
    """Tokens a request is likely to cost a provider's minute: its prompts and its reply."""
    reply = request.max_output_tokens or OUTPUT_RESERVE_TOKENS
    return estimate_tokens(request.prompt) + estimate_tokens(request.system or "") + reply
