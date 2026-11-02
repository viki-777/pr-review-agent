"""L8 reliability: bound how long we wait on an external call (GitHub API,
LLM provider) so a stalled dependency can't hang the pipeline forever
(design doc L8 / ADR "Tool / API timeout ... Timeout-and-retry, graceful
degradation, circuit breaker on a dead service").

Just `asyncio.wait_for` under a name that matches the other three reliability
modules -- stdlib already does this, no reason to reinvent it (ladder rung 3).
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, TypeVar

T = TypeVar("T")


async def with_timeout(coro: Awaitable[T], seconds: float) -> T:
    """Await `coro`, raising `asyncio.TimeoutError` if it runs longer than
    `seconds`."""
    return await asyncio.wait_for(coro, timeout=seconds)
