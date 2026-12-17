"""Builds the `LLMClient` from settings, so agents never wire providers themselves.

Gemini is preferred, Groq is the fallback (D-07) and OpenRouter a third provider for the same
open model (D-117). A provider with no key is left out rather than failing, so a developer with
only one key can still run; with no key at all the error says which variables to set.
"""

from __future__ import annotations

from lineageheal.core.errors import ConfigurationError
from lineageheal.core.settings import Settings
from lineageheal.llm.client import Endpoint, LLMClient
from lineageheal.llm.gemini import GeminiProvider
from lineageheal.llm.groq import GroqProvider
from lineageheal.llm.limiter import TokenBucket, TokenWindow
from lineageheal.llm.openrouter import OpenRouterProvider

PROVIDERS = ("gemini", "groq", "openrouter")


def provider_order(settings: Settings) -> list[str]:
    """The provider names in `LLM_PROVIDER_ORDER`, preferred first.

    Raises:
        ConfigurationError: A name is not a provider, or one is listed twice.
    """
    names = [
        name.strip().lower() for name in settings.llm_provider_order.split(",") if name.strip()
    ]
    unknown = [n for n in names if n not in PROVIDERS]
    if unknown or len(set(names)) != len(names) or not names:
        raise ConfigurationError(
            f"LLM_PROVIDER_ORDER must list each of {', '.join(PROVIDERS)} at most once, "
            f"not {settings.llm_provider_order!r}"
        )
    return names


def build_endpoints(settings: Settings) -> list[Endpoint]:
    """Return one rate-limited endpoint per configured provider, in `LLM_PROVIDER_ORDER`.

    Raises:
        ConfigurationError: The order names an unknown provider, or no provider's key
            (GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY) is set.
    """
    endpoints: list[Endpoint] = []
    timeout = settings.llm_attempt_timeout_seconds
    for name in provider_order(settings):
        if name == "gemini" and settings.gemini_api_key is not None:
            endpoints.append(
                Endpoint(
                    GeminiProvider(
                        settings.gemini_api_key,
                        standard_model=settings.gemini_model,
                        light_model=settings.gemini_light_model,
                        timeout_seconds=timeout,
                    ),
                    TokenBucket(settings.gemini_requests_per_minute),
                    _window(settings.gemini_tokens_per_minute),
                )
            )
        if name == "groq" and settings.groq_api_key is not None:
            endpoints.append(
                Endpoint(
                    GroqProvider(
                        settings.groq_api_key, model=settings.groq_model, timeout_seconds=timeout
                    ),
                    TokenBucket(settings.groq_requests_per_minute),
                    _window(settings.groq_tokens_per_minute),
                )
            )
        if name == "openrouter" and settings.openrouter_api_key is not None:
            endpoints.append(
                Endpoint(
                    OpenRouterProvider(
                        settings.openrouter_api_key,
                        model=settings.openrouter_model,
                        timeout_seconds=timeout,
                    ),
                    TokenBucket(settings.openrouter_requests_per_minute),
                    _window(settings.openrouter_tokens_per_minute),
                )
            )
    if not endpoints:
        raise ConfigurationError(
            "No LLM provider is configured; set GEMINI_API_KEY, GROQ_API_KEY or "
            "OPENROUTER_API_KEY in .env"
        )
    return endpoints


def _window(tokens_per_minute: int) -> TokenWindow | None:
    """A token window for a provider with a per-minute token limit; 0 means none."""
    return TokenWindow(tokens_per_minute) if tokens_per_minute > 0 else None


def build_client(settings: Settings) -> LLMClient:
    """Create the client agents use, from the configured providers."""
    return LLMClient(
        build_endpoints(settings),
        call_deadline_seconds=settings.llm_call_deadline_seconds,
        cooldown_seconds=settings.llm_cooldown_seconds,
    )
