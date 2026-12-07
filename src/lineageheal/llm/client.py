"""The one entry point agents use to call a model (IF-SW-05, NFR-REL-03).

The client puts a rate limiter in front of each provider, retries transient failures with
backoff, and moves to the next provider when one keeps failing or is out of quota. A request
larger than one provider accepts goes straight to the next, without a retry, a wait or a
cooldown, since that provider is healthy and would refuse the same request again. A request the
provider rejects outright is raised at once, since another attempt would fail the same way.
Structured output is validated against a Pydantic model, with one correction round if the model
returns something that does not fit.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

import structlog
from pydantic import BaseModel, ValidationError
from tenacity import RetryCallState, Retrying, retry_if_exception

from lineageheal.llm.limiter import TokenBucket, TokenWindow
from lineageheal.llm.provider import Provider
from lineageheal.llm.tokens import estimate_request_tokens
from lineageheal.llm.types import (
    Completion,
    LLMError,
    LLMRequest,
    RateLimitedError,
    RequestTooLargeError,
    ServerError,
    StructuredCompletion,
    StructuredOutputError,
)

log = structlog.get_logger(__name__)

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


@dataclass(slots=True)
class Usage:
    """What a client has used so far: successful calls and the tokens they were billed for.

    `unanswered` counts calls that no provider answered because every one was rate-limited or
    failing, the sign of a spent quota or an outage rather than of a bad request (LH-144).
    `waited_seconds` is the time spent holding calls back for a provider: pacing for its request
    and token quotas, and backing off before a retry. It is the provider's time, not the caller's
    work, so budgets and reported times leave it out (LH-145).
    """

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    unanswered: int = 0
    waited_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class Endpoint:
    """A provider and the limiters that keep calls to it within its quota.

    `tokens` paces calls by tokens per minute when the provider limits them (LH-129); None for a
    provider whose token limit is not a concern.
    """

    provider: Provider
    limiter: TokenBucket
    tokens: TokenWindow | None = None


class LLMClient:
    """Calls models through an ordered list of endpoints: the first is preferred."""

    def __init__(
        self,
        endpoints: Sequence[Endpoint],
        *,
        attempts: int = 3,
        base_delay_seconds: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        call_deadline_seconds: float | None = None,
        cooldown_seconds: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create a client.

        Args:
            endpoints: Providers in order of preference; at least one.
            attempts: Tries per provider for a transient failure before moving on.
            base_delay_seconds: First backoff; each further try doubles it.
            sleep: Blocks for the given seconds (injected so tests do not wait).
            call_deadline_seconds: Longest to keep retrying one provider for one call; no new
                attempt starts once it has passed. None means only `attempts` limits it. A call
                already in flight is bounded by the provider's own timeout.
            cooldown_seconds: How long a provider that failed all its attempts is passed over
                in favour of the next, so a struggling provider is not paid for on every call.
                Zero never skips one.
            clock: Monotonic seconds (injected so tests need no real time).
        """
        if not endpoints:
            raise ValueError("at least one endpoint is required")
        self._endpoints = tuple(endpoints)
        self._attempts = attempts
        self._base_delay = base_delay_seconds
        self._sleep = sleep
        self._deadline = call_deadline_seconds
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._cooling_until: dict[int, float] = {}
        # Cumulative; the benchmark takes the difference around one fault to cost its systems.
        self.usage = Usage()

    def complete(self, request: LLMRequest) -> Completion:
        """Get an answer from the first provider that gives one.

        Raises:
            BadRequestError: A provider rejected the request itself.
            LLMError: Every provider failed; the last provider's error is raised.
        """
        last: LLMError | None = None
        order = self._order()
        for position, index in enumerate(order):
            endpoint = self._endpoints[index]
            has_next = position < len(order) - 1
            try:
                completion = self._call(endpoint, request, has_next=has_next)
            except RequestTooLargeError as error:
                log.warning(
                    "llm_request_too_large",
                    provider=endpoint.provider.name,
                    falling_back=has_next,
                )
                last = error
                continue
            except (RateLimitedError, ServerError) as error:
                log.warning(
                    "llm_provider_failed",
                    provider=endpoint.provider.name,
                    error=type(error).__name__,
                    falling_back=has_next,
                )
                last = error
                if self._cooldown > 0:
                    self._cooling_until[index] = self._clock() + self._cooldown
                continue
            self._cooling_until.pop(index, None)
            self.usage.calls += 1
            self.usage.input_tokens += completion.input_tokens
            self.usage.output_tokens += completion.output_tokens
            log.info(
                "llm_call",
                provider=completion.provider,
                model=completion.model,
                input_tokens=completion.input_tokens,
                output_tokens=completion.output_tokens,
                latency_seconds=round(completion.latency_seconds, 3),
                fell_back=position > 0,
            )
            return completion
        if last is None or isinstance(last, (RateLimitedError, ServerError)):
            self.usage.unanswered += 1
        raise last or LLMError("no provider answered")

    def complete_structured[T: BaseModel](
        self, request: LLMRequest, schema: type[T]
    ) -> StructuredCompletion[T]:
        """Get an answer that validates as `schema`, asking once more if it does not.

        Raises:
            StructuredOutputError: The correction did not produce valid JSON either.
        """
        json_schema = schema.model_json_schema()
        instruction = (
            "Reply with only a JSON object that matches this JSON Schema, with no other text:\n"
            + json.dumps(json_schema)
        )
        system = f"{request.system}\n\n{instruction}" if request.system else instruction
        asked = replace(request, system=system, json_schema=json_schema)

        first = self.complete(asked)
        problem = _validation_problem(first.text, schema)
        if isinstance(problem, BaseModel):
            return StructuredCompletion(problem, (first,))
        retry = replace(
            asked,
            prompt=f"{request.prompt}\n\nYour previous reply was not valid: {problem} "
            "Reply again with only the corrected JSON.",
        )
        second = self.complete(retry)
        outcome = _validation_problem(second.text, schema)
        if isinstance(outcome, BaseModel):
            return StructuredCompletion(outcome, (first, second))
        raise StructuredOutputError(f"the reply did not fit {schema.__name__}: {outcome}")

    def _order(self) -> list[int]:
        """Providers in the order to try them: those not cooling down first, then the rest.

        A provider that failed recently goes to the back rather than out, so an outage that has
        ended is noticed, and if every provider is cooling they are all still tried.
        """
        now = self._clock()
        ready = [i for i in range(len(self._endpoints)) if self._cooling_until.get(i, 0.0) <= now]
        cooling = [i for i in range(len(self._endpoints)) if i not in ready]
        return ready + cooling

    def _call(self, endpoint: Endpoint, request: LLMRequest, *, has_next: bool) -> Completion:
        def should_retry(error: BaseException) -> bool:
            # With another provider to go to, waiting out a quota is wasted time.
            if isinstance(error, RateLimitedError):
                return not has_next
            return isinstance(error, ServerError)

        deadline = None if self._deadline is None else self._clock() + self._deadline

        def stop(state: RetryCallState) -> bool:
            if state.attempt_number >= self._attempts:
                return True
            # Do not start a wait that would carry the call past its deadline.
            return deadline is not None and self._clock() + self._wait(state) >= deadline

        retrying = Retrying(
            stop=stop,
            retry=retry_if_exception(should_retry),
            wait=self._wait,
            sleep=self._hold,
            reraise=True,
        )
        for attempt in retrying:
            with attempt:
                self.usage.waited_seconds += endpoint.limiter.acquire()
                self._pace(endpoint, request, has_next=has_next)
                completion = endpoint.provider.complete(request)
                if endpoint.tokens is not None:
                    spent = completion.input_tokens + completion.output_tokens
                    endpoint.tokens.record(spent or estimate_request_tokens(request))
                return completion
        raise AssertionError("unreachable")  # pragma: no cover

    def _pace(self, endpoint: Endpoint, request: LLMRequest, *, has_next: bool) -> None:
        """Hold a call until the provider's minute has room for its tokens (LH-129).

        A request larger than the whole minute can never be sent there, so it goes elsewhere as
        too large. With another provider to go to, waiting for the minute to clear is wasted
        time, as with a refused quota; with none, the client waits, which is shorter than a
        refusal and the retries after it.
        """
        window = endpoint.tokens
        if window is None:
            return
        needed = estimate_request_tokens(request)
        name = endpoint.provider.name
        if needed > window.limit:
            raise RequestTooLargeError(
                f"{name} allows {window.limit} tokens a minute; this request is about {needed}"
            )
        wait = window.wait_for(needed)
        if wait <= 0:
            return
        if has_next:
            raise RateLimitedError(f"{name}'s tokens for this minute are spent", retry_after=wait)
        log.info("llm_waiting_for_tokens", provider=name, seconds=round(wait, 1), tokens=needed)
        self._hold(wait)

    def _hold(self, seconds: float) -> None:
        """Wait for a provider, counting the time as waited rather than worked."""
        self._sleep(seconds)
        self.usage.waited_seconds += seconds

    def _wait(self, state: RetryCallState) -> float:
        error = state.outcome.exception() if state.outcome else None
        if isinstance(error, RateLimitedError) and error.retry_after is not None:
            return error.retry_after
        return float(self._base_delay * 2 ** (state.attempt_number - 1))


def _validation_problem[T: BaseModel](text: str, schema: type[T]) -> T | str:
    """The parsed model, or a short description of why `text` does not fit."""
    fenced = _FENCE.match(text)
    body = fenced.group(1) if fenced else text.strip()
    try:
        return schema.model_validate_json(body)
    except ValidationError as error:
        issues = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'reply'}: {e['msg']}" for e in error.errors()
        )
        return f"{issues}."
