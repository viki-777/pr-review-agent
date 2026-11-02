"""L8 reliability: retry-with-backoff for a call that fails transiently
(a stalled GitHub API, a flaky LLM provider timeout) -- design doc L8 /
ADR "Tool / API timeout ... Retries with backoff, circuit breakers".

`sleep` is injectable so tests can prove the retry loop runs N times without
sleeping through real backoff (a `sleep` that just counts calls, or
`asyncio.sleep(0)`, keeps the suite fast and deterministic).
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


async def retry_with_backoff(
    fn: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay: float = 0.1,
    exceptions: tuple[type[BaseException], ...] = (Exception,),
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """Call `fn()` up to `attempts` times, sleeping `base_delay * 2**n`
    between tries on any of `exceptions`. Re-raises the last exception if
    every attempt fails."""
    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            return await fn()
        except exceptions as exc:
            last_exc = exc
            if attempt < attempts - 1:
                await sleep(base_delay * (2**attempt))
    assert last_exc is not None  # attempts >= 1 guarantees this
    raise last_exc
