"""The OpenRouter provider: a third provider for the same open model (D-117, LH-149).

OpenRouter routes OpenAI-compatible `chat/completions` requests to many hosts, including free
variants of open models (IDs ending in `:free`). It is here for quota, not for a different
model: the free `openai/gpt-oss-120b` is the model Groq serves, so a benchmark run that falls
back to OpenRouter is still answered by the same model. The protocol is Groq's, so this reuses
`GroqProvider` and changes only the address and the name. No attribution headers
(`HTTP-Referer`, `X-Title`) are sent: they are optional and would name the project to a third
party.
"""

from __future__ import annotations

import httpx
from pydantic import SecretStr

from lineageheal.llm.groq import GroqProvider

BASE_URL = "https://openrouter.ai/api/v1"


class OpenRouterProvider(GroqProvider):
    """Calls one OpenRouter-hosted model for every tier."""

    name = "openrouter"

    def __init__(
        self,
        api_key: SecretStr,
        *,
        model: str,
        client: httpx.Client | None = None,
        base_url: str = BASE_URL,
        timeout_seconds: float = 90.0,
    ) -> None:
        """Create a provider; the arguments are `GroqProvider`'s, with OpenRouter's address."""
        super().__init__(
            api_key, model=model, client=client, base_url=base_url, timeout_seconds=timeout_seconds
        )
