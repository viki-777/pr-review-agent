"""L8 reliability: fail fast against a dependency that's already down,
instead of retrying into a stall on every single call (design doc L8 / ADR
"circuit breaker on a dead service").

Three states, the standard shape: closed (calls go through), open (calls are
rejected immediately, `fn` is never invoked), half-open (one trial call is
let through after `reset_timeout` to see if the dependency recovered).

`clock` is injectable so tests can prove the open -> half-open transition
without a real sleep.

Counting semantics (documented, not accidental): `call()` counts one
*call* to `fn`, not one raw exception. `github_client.py` wraps
`retry_with_backoff` INSIDE `breaker.call(...)` -- the breaker only ever
sees `retry_with_backoff`'s own final outcome, so 3 raw failures that
retry.py absorbs and retries within a single `retry_with_backoff` call
(e.g. `attempts=3`, all 3 fail) surface to the breaker as exactly ONE
consecutive failure, not 3. That's intentional: the breaker's job is
"is the dependency down", and retry.py already spent real time proving a
single logical attempt didn't work -- double-counting each of retry's
internal tries would trip the breaker on 1 flaky call instead of on
`failure_threshold` genuinely separate ones.

ponytail: single-process in-memory state, one breaker instance per client.
Fine at this project's scale (single worker, per decisions-manifest). Move
state to Redis if breaker decisions ever need to be shared across processes.
"""
from __future__ import annotations

import time
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


class CircuitOpenError(Exception):
    """Raised instead of calling the wrapped function while the breaker is
    open -- the guarded call was never made."""


class CircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        reset_timeout: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._threshold = failure_threshold
        self._reset_timeout = reset_timeout
        self._clock = clock
        self._consecutive_failures = 0
        self._opened_at: float | None = None

    @property
    def is_open(self) -> bool:
        """True while the breaker is rejecting calls. Auto-clears (moves to
        half-open) once `reset_timeout` has elapsed since it opened -- the
        next `call()` is then let through as a trial."""
        if self._opened_at is None:
            return False
        return (self._clock() - self._opened_at) < self._reset_timeout

    async def call(self, fn: Callable[[], Awaitable[T]]) -> T:
        if self.is_open:
            raise CircuitOpenError("circuit breaker open -- failing fast")
        try:
            result = await fn()
        except Exception:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._threshold:
                self._opened_at = self._clock()
            raise
        else:
            self._consecutive_failures = 0
            self._opened_at = None
            return result
