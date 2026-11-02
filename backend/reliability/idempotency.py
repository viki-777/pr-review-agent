"""L8 reliability: process-scoped dedup of distinct calls with the same
key -- a repeat call with the same key returns the cached result of the
first instead of invoking `fn` again.

CORRECTED under M8 VERIFY: this module's docstring used to claim it guards
"GitHub accepted the POST but the response was lost" -- the scenario
retry.py's own internal loop creates on a timeout-then-succeed call. It
cannot do that, and moving this cache to a different position in the call
stack would not change that: `github_client.py` places this cache ABOVE
`breaker.call(lambda: retry_with_backoff(post_once))`, so one call to
`post_review()` is one call to `IdempotencyCache.call()`, which populates
its cache only once that ONE call returns. `retry_with_backoff`'s internal
retries happen entirely INSIDE that single outer call, before anything is
cached -- there is no dedup boundary between attempt 1 (times out after
GitHub already accepted it) and attempt 2 (a real second POST). The
verifier reproduced exactly this: a timeout-then-succeed `post_once` made
2 real network POSTs, and the cache never intercepted either.

What this cache DOES guard: a second, DISTINCT top-level call to
`post_review()` with an identical key (repo/pr/event/body) -- e.g. a bug
elsewhere in our own code invoking it twice for the same review -- returns
the first call's cached result instead of posting again. That is real
protection, just not against retry.py's own duplicate POSTs.

Preventing the retry-timeout double-POST for real would need a
server-side idempotency key GitHub honors on this endpoint so a duplicate
POST is a no-op server-side -- the GitHub PR reviews API has no such
mechanism, so no purely client-side cache (here or anywhere else in the
call chain) can close this gap. Stated plainly rather than left implied.

Distinct from M1's ingress idempotency (X-GitHub-Delivery dedup, stops a
redelivered *webhook* from re-queuing a review) -- this one is on the
egress side, deduping our own outbound calls.

ponytail: in-memory dict, unbounded, one process. Fine for this project's
actual scale (single worker, a handful of PRs/day). Swap for a TTL'd store
(Redis) if the process can restart mid-retry or run multiple workers.
"""
from __future__ import annotations

from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


class IdempotencyCache:
    def __init__(self):
        self._results: dict[str, object] = {}

    async def call(self, key: str, fn: Callable[[], Awaitable[T]]) -> T:
        """Run `fn()` at most once per `key`; a repeat call with the same
        key returns the cached result without invoking `fn` again."""
        if key in self._results:
            return self._results[key]  # type: ignore[return-value]
        result = await fn()
        self._results[key] = result
        return result
