"""Token bucket rate limiter.

Each key (an API client id) has a bucket that holds up to `burst` tokens and refills at
`rate` tokens per second; a request takes one token. The state lives in the memory of this
process: with several workers every process would allow the full rate on its own.
The check has no awaits, so it is atomic inside one event loop.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: float  # seconds until one token is available (0 when allowed)


class TokenBucketLimiter:
    def __init__(
        self, rate: float, burst: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        if rate <= 0 or burst < 1:
            raise ValueError("rate must be positive and burst at least 1")
        self.rate = rate
        self.burst = burst
        self._clock = clock
        self._buckets: dict[int, tuple[float, float]] = {}  # key -> (tokens, last check)

    def check(self, key: int) -> Decision:
        now = self._clock()
        tokens, last = self._buckets.get(key, (float(self.burst), now))
        tokens = min(float(self.burst), tokens + (now - last) * self.rate)
        if tokens >= 1.0:
            self._buckets[key] = (tokens - 1.0, now)
            return Decision(True, 0.0)
        self._buckets[key] = (tokens, now)
        return Decision(False, (1.0 - tokens) / self.rate)


def build_limiter(enabled: bool, rate: float, burst: int) -> TokenBucketLimiter | None:
    return TokenBucketLimiter(rate, burst) if enabled else None
