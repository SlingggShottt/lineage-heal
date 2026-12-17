"""IF-SW-05, NFR-REL-03: the OpenRouter provider reuses Groq's wire format, with respx."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from pydantic import SecretStr

from lineageheal.llm.openrouter import BASE_URL, OpenRouterProvider
from lineageheal.llm.types import LLMRequest, RateLimitedError, ServerError

KEY = "test-key-do-not-leak"
URL = f"{BASE_URL}/chat/completions"


def provider() -> OpenRouterProvider:
    return OpenRouterProvider(SecretStr(KEY), model="openai/gpt-oss-120b:free")


@respx.mock
def test_it_posts_to_openrouter_with_the_key_and_names_itself() -> None:
    route = respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-120b:free",
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 1},
            },
        )
    )

    result = provider().complete(LLMRequest(prompt="hi"))

    assert (result.provider, result.model, result.text) == (
        "openrouter",
        "openai/gpt-oss-120b:free",
        "ok",
    )
    request = route.calls.last.request
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content)["model"] == "openai/gpt-oss-120b:free"
    # Optional attribution headers would name the project to a third party.
    assert "HTTP-Referer" not in request.headers
    assert "X-Title" not in request.headers


@respx.mock
def test_a_spent_free_quota_is_a_rate_limit_named_after_openrouter() -> None:
    respx.post(URL).mock(return_value=httpx.Response(429, headers={"retry-after": "30"}))

    with pytest.raises(RateLimitedError, match=r"^openrouter quota reached") as raised:
        provider().complete(LLMRequest(prompt="hi"))

    assert raised.value.retry_after == 30.0


@respx.mock
def test_an_error_body_without_choices_is_transient_and_never_shows_the_key() -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(200, json={"error": {"message": f"upstream busy {KEY}"}})
    )

    with pytest.raises(ServerError, match=r"^openrouter returned no text") as raised:
        provider().complete(LLMRequest(prompt="hi"))

    assert KEY not in str(raised.value)
