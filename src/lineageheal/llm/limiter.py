"""Client-side limits, so free-tier quotas are respected before a provider has to refuse.

A token bucket refills continuously. With the default capacity of one, calls are spaced evenly
(60 / requests-per-minute seconds apart), which is the safest reading of a per-minute quota that
may be enforced over any sliding window.

A free tier can also cap the tokens spent per minute (Groq: 8,000 for `openai/gpt-oss-120b`), and
a few large calls reach that long before the request count does (LH-129). A token window keeps
the tokens each call actually used for a sliding minute and says how long until a new request
fits. The clock and the sleep are injected so tests run instantly and deterministically.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

WINDOW_SECONDS = 60.0


class TokenBucket:
    """Hands out permission to call a provider at no more than a steady rate."""

    def __init__(
        self,
        requests_per_minute: float,
        *,
        capacity: int = 1,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Create a full bucket.

        Args:
            requests_per_minute: Sustained rate; must be positive.
            capacity: How many calls may go back to back after a quiet period.
            clock: Monotonic time in seconds.
            sleep: Blocks for the given seconds.
        """
        if requests_per_minute <= 0 or capacity < 1:
            raise ValueError("requests_per_minute and capacity must be positive")
        self._rate = requests_per_minute / 60.0
        self._capacity = float(capacity)
        self._clock = clock
        self._sleep = sleep
        self._tokens = self._capacity
        self._updated = clock()

    def acquire(self) -> float:
        """Wait until a call is allowed and return how long that took, in seconds."""
        waited = 0.0
        while True:
            now = self._clock()
            self._tokens = min(self._capacity, self._tokens + (now - self._updated) * self._rate)
            self._updated = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return waited
            pause = (1.0 - self._tokens) / self._rate
            self._sleep(pause)
            waited += pause


class TokenWindow:
    """The tokens spent with a provider over the last minute, against its per-minute limit."""

    def __init__(
        self, tokens_per_minute: int, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """Create an empty window.

        Args:
            tokens_per_minute: The provider's limit; must be positive.
            clock: Monotonic time in seconds.
        """
        if tokens_per_minute <= 0:
            raise ValueError("tokens_per_minute must be positive")
        self.limit = tokens_per_minute
        self._clock = clock
        self._spent: deque[tuple[float, int]] = deque()

    def wait_for(self, tokens: int) -> float:
        """Seconds until `tokens` more fit in the window: 0 when they fit now.

        A request larger than the whole limit never fits; the caller checks `limit` first.
        """
        now = self._clock()
        while self._spent and self._spent[0][0] <= now - WINDOW_SECONDS:
            self._spent.popleft()
        excess = sum(spent for _, spent in self._spent) + tokens - self.limit
        if excess <= 0:
            return 0.0
        # The oldest calls leave the window first; wait until enough of them have.
        freed = 0
        for at, spent in self._spent:
            freed += spent
            if freed >= excess:
                return at + WINDOW_SECONDS - now
        return WINDOW_SECONDS

    def record(self, tokens: int) -> None:
        """Count a call's tokens from now, when the provider has answered it."""
        self._spent.append((self._clock(), tokens))
