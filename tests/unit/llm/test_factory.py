"""D-07: the factory wires Gemini first and Groq second, from settings alone."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from lineageheal.core.errors import ConfigurationError
from lineageheal.core.settings import Settings
from lineageheal.llm.factory import build_client, build_endpoints
from lineageheal.llm.tokens import OUTPUT_RESERVE_TOKENS


def settings(**keys: SecretStr) -> Settings:
    # Explicit None for both keys, and no .env file, so a developer's real keys never reach a test.
    values: dict[str, SecretStr | None] = {
        "gemini_api_key": None,
        "groq_api_key": None,
        "openrouter_api_key": None,
    }
    values.update(keys)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_gemini_is_preferred_and_groq_is_the_fallback() -> None:
    endpoints = build_endpoints(
        settings(gemini_api_key=SecretStr("g"), groq_api_key=SecretStr("q"))
    )

    assert [e.provider.name for e in endpoints] == ["gemini", "groq"]


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({"gemini_api_key": SecretStr("g")}, ["gemini"]),
        ({"groq_api_key": SecretStr("q")}, ["groq"]),
    ],
)
def test_a_provider_without_a_key_is_left_out(
    keys: dict[str, SecretStr], expected: list[str]
) -> None:
    assert [e.provider.name for e in build_endpoints(settings(**keys))] == expected


def test_no_keys_is_an_error_that_names_the_variables() -> None:
    with pytest.raises(ConfigurationError, match="GEMINI_API_KEY"):
        build_client(settings())


def both(**extra: str | float) -> Settings:
    return Settings(  # type: ignore[arg-type]
        _env_file=None,
        gemini_api_key=SecretStr("g"),
        groq_api_key=SecretStr("q"),
        openrouter_api_key=None,
        **extra,
    )


def test_the_provider_order_setting_puts_groq_first() -> None:
    endpoints = build_endpoints(both(llm_provider_order="groq,gemini"))

    assert [e.provider.name for e in endpoints] == ["groq", "gemini"]


def test_a_provider_without_a_key_is_left_out_whatever_the_order() -> None:
    only_gemini = Settings(  # type: ignore[arg-type]
        _env_file=None,
        gemini_api_key=SecretStr("g"),
        groq_api_key=None,
        openrouter_api_key=None,
    )

    endpoints = build_endpoints(
        only_gemini.model_copy(update={"llm_provider_order": "groq,gemini"})
    )

    assert [e.provider.name for e in endpoints] == ["gemini"]


@pytest.mark.parametrize("order", ["gemini,gpt", "gemini,gemini", ",", ""])
def test_an_unusable_order_is_a_configuration_error_naming_the_setting(order: str) -> None:
    with pytest.raises(ConfigurationError, match="LLM_PROVIDER_ORDER"):
        build_endpoints(both(llm_provider_order=order))


def test_the_attempt_timeout_reaches_every_provider() -> None:
    endpoints = build_endpoints(both(llm_attempt_timeout_seconds=12.0))

    for endpoint in endpoints:
        assert endpoint.provider._client.timeout.read == 12.0  # type: ignore[attr-defined]


def test_the_client_gets_the_deadline_and_cooldown_from_settings() -> None:
    llm = build_client(both(llm_call_deadline_seconds=45.0, llm_cooldown_seconds=20.0))

    assert llm._deadline == 45.0
    assert llm._cooldown == 20.0


def test_groq_is_paced_by_its_free_tier_tokens_and_gemini_is_not_by_default() -> None:
    endpoints = build_endpoints(
        settings(gemini_api_key=SecretStr("g"), groq_api_key=SecretStr("q"))
    )

    tokens = {e.provider.name: e.tokens for e in endpoints}
    assert tokens["gemini"] is None
    assert tokens["groq"] is not None
    assert tokens["groq"].limit == 8000


def test_a_token_limit_of_zero_turns_pacing_off() -> None:
    values = {"groq_api_key": SecretStr("q"), "gemini_api_key": None}
    endpoints = build_endpoints(
        Settings(_env_file=None, groq_tokens_per_minute=0, **values)  # type: ignore[arg-type]
    )

    assert endpoints[0].tokens is None


def test_a_fixer_prompt_at_its_budget_fits_in_a_minute_of_groq_with_room_for_the_reply() -> None:
    """The Fixer's budget (LH-126) and the client's pacing (LH-129) must agree by default."""
    defaults = settings()

    needed = defaults.fixer_max_prompt_tokens + OUTPUT_RESERVE_TOKENS

    assert needed <= defaults.groq_tokens_per_minute


def test_openrouter_is_the_third_provider_and_serves_the_free_variant_of_groqs_model() -> None:
    endpoints = build_endpoints(
        settings(
            gemini_api_key=SecretStr("g"),
            groq_api_key=SecretStr("q"),
            openrouter_api_key=SecretStr("o"),
        )
    )

    assert [e.provider.name for e in endpoints] == ["gemini", "groq", "openrouter"]
    defaults = Settings(_env_file=None)  # type: ignore[call-arg]
    assert defaults.openrouter_model == f"{defaults.groq_model}:free"


def test_openrouter_alone_is_enough_and_the_order_can_put_it_first() -> None:
    only = build_endpoints(settings(openrouter_api_key=SecretStr("o")))
    assert [e.provider.name for e in only] == ["openrouter"]

    first = build_endpoints(
        settings(
            groq_api_key=SecretStr("q"),
            openrouter_api_key=SecretStr("o"),
            llm_provider_order="openrouter,groq",  # type: ignore[arg-type]
        )
    )
    assert [e.provider.name for e in first] == ["openrouter", "groq"]


def test_no_keys_names_every_provider_variable() -> None:
    with pytest.raises(ConfigurationError, match="OPENROUTER_API_KEY"):
        build_client(settings())
