"""Economics (design doc Phase 16 / ADR-004): BudgetGuard reads today's
running spend and hard-blocks the next LLM call *before it is made* once
`DAILY_BUDGET_USD` is exceeded (D2a: cap raised to $1.00 to allow real
embeddings; still caps a runaway loop at pocket change).

The spend source is injectable (`spend_reader`) so `check()` can be unit
tested without a live database -- production wires the default,
`_read_today_spend`, which sums `agent_health_1m.cost_usd` for the current
UTC day. TimescaleDB continuous aggregates default to real-time aggregation
(the materialized part unioned with a live query over not-yet-materialized
raw rows), so this sees today's spend immediately -- no manual REFRESH
needed, verified live against the Tiger service.

Two modes, one class:

- Default (`background=False`): `check()` awaits `spend_reader()` directly
  and raises deterministically -- correct for a standalone call (this is
  what the tests below exercise) or any caller that can afford to wait on
  a DB round-trip.

- `background=True`: `check()` never awaits real I/O -- it reads the last
  cached value and kicks a best-effort refresh in the background (same
  "best-effort, never sink the caller" pattern as telemetry elsewhere in
  this tree). base_agent.py's singleton uses this mode: `check()` runs
  inside one of up to 4 concurrent specialist fan-out tasks, and a real
  DB round-trip there was observed to lose a genuine race against
  LangGraph's fan-out -- a sibling node (`docs`) failing synchronously,
  before any await, got scheduled and raised while security/quality/tests
  were still suspended awaiting `asyncpg.connect()`, so LangGraph cancelled
  them before they could checkpoint (M4's
  `test_resume_after_crash_skips_completed_node` started failing
  deterministically once this guard added a real await to that hot path).
  Blocking mode doesn't have this problem, background mode doesn't either
  -- only "await real I/O inside the fan-out" does.

  Background mode's HONEST semantics (fixed under M8 VERIFY -- the
  previous version of this docstring claimed "a few seconds of staleness
  is the honest ceiling," which was false: a cache that never warms, or a
  `spend_reader` that keeps failing, fails OPEN *forever*, with no bound
  at all):

  `check()` tolerates a cached value up to `max_unguarded_seconds` old
  (default: `cache_ttl`), measured from the last CONFIRMED good read (or
  from construction, if there has never been one). Within that window it
  fails open on a cold/stale cache, same as before -- still a real,
  documented gap, but a bounded one. Once that window is exceeded --
  whether because the cache has never warmed, or because `spend_reader`
  has kept failing on every background refresh since the last good read
  -- `check()` raises `BudgetExceededError` itself (fail CLOSED): a guard
  that can no longer vouch for the number blocks rather than guesses.
  Worst case unguarded spend is therefore bounded to whatever accrues in
  `max_unguarded_seconds` of wall time, not unbounded. This still adds no
  blocking `await` on real I/O to the hot path -- raising is synchronous;
  only the fire-and-forget background refresh touches `spend_reader`, so
  the M4 race above is unaffected by this fix.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Awaitable, Callable

import asyncpg

from backend.reliability.timeout import with_timeout

SpendReader = Callable[[], Awaitable[float]]

_SPEND_SQL = """
SELECT COALESCE(SUM(cost_usd), 0)::float
FROM agent_health_1m
WHERE bucket >= date_trunc('day', now() AT TIME ZONE 'UTC')
"""


class BudgetExceededError(Exception):
    """Raised by BudgetGuard.check() when today's spend is already at or
    over the daily cap. The caller must not make the LLM call it was about
    to make -- check() never calls the guarded function itself, so raising
    here is what prevents that call."""


class BudgetUnknownError(BudgetExceededError):
    """Raised instead of the plain BudgetExceededError when the guard fails
    closed for a DIFFERENT reason: it cannot vouch for today's spend at all
    (cache cold or stale beyond `max_unguarded_seconds`), not because a
    confirmed read actually saw spend over the cap. Subclasses
    BudgetExceededError so any existing `except BudgetExceededError` /
    `pytest.raises(BudgetExceededError)` still catches it -- callers that
    want to tell "spending too much" apart from "can't tell how much we're
    spending" (M8 VERIFY flagged this conflation: a DB outage showed up in
    metrics as budget overruns) can catch this subtype first."""


async def _read_today_spend() -> float:
    async def _query() -> float:
        conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
        try:
            return await conn.fetchval(_SPEND_SQL)
        finally:
            await conn.close()

    # M8: bound the worst-case hang on a dead/black-holed DB instead of
    # relying on asyncpg's own (much longer) default -- wires timeout.py,
    # which otherwise had no caller. Feeds directly into the staleness
    # bound below: a background refresh that can hang forever would let
    # `_cached_at` go stale forever too.
    return await with_timeout(_query(), seconds=10.0)


class BudgetGuard:
    def __init__(
        self,
        *,
        daily_cap_usd: float | None = None,
        spend_reader: SpendReader = _read_today_spend,
        background: bool = False,
        cache_ttl: float = 5.0,
        max_unguarded_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._cap = (
            daily_cap_usd
            if daily_cap_usd is not None
            else float(os.environ.get("DAILY_BUDGET_USD", "0"))
        )
        self._spend_reader = spend_reader
        self._background = background
        self._cache_ttl = cache_ttl
        # How long a cold/stale cache is tolerated (fail open) before
        # check() gives up vouching and fails closed instead. Defaults to
        # cache_ttl -- no separate knob needed unless a caller wants the
        # bound looser/tighter than the refresh cadence itself.
        self._max_unguarded = (
            max_unguarded_seconds if max_unguarded_seconds is not None else cache_ttl
        )
        self._clock = clock
        self._cached_spend: float | None = None
        # Baseline is "now", not 0.0: staleness is measured from the last
        # CONFIRMED good read, or from construction if there has never
        # been one -- same field covers both the cold-start window and a
        # sustained spend_reader outage after a prior successful read.
        self._cached_at: float = clock()
        self._refresh_task: asyncio.Task | None = None

    async def check(self) -> None:
        """Raise BudgetExceededError if today's spend is already at/over the
        cap -- OR if the guard can no longer vouch for the number (cold or
        stale beyond `max_unguarded_seconds` in background mode; see the
        module docstring). Call this BEFORE making the LLM call it guards."""
        spend = await self._spend()
        if spend is not None and spend >= self._cap:
            raise BudgetExceededError(
                f"daily spend ${spend:.4f} >= cap ${self._cap:.2f}"
            )

    async def _spend(self) -> float | None:
        if not self._background:
            try:
                return await self._spend_reader()
            except Exception as exc:
                raise BudgetUnknownError("Cannot verify spend; blocking new model calls") from exc

        now = self._clock()
        if self._cached_spend is None or (now - self._cached_at) >= self._cache_ttl:
            self._kick_background_refresh()

        unguarded_for = now - self._cached_at
        if unguarded_for >= self._max_unguarded:
            # Cold (never warmed) or stale beyond the bound (sustained
            # spend_reader failure) -- fail CLOSED rather than guess.
            # Synchronous raise, no await added to the hot path. This is
            # "can't tell", not "confirmed over cap" -- BudgetUnknownError
            # (a BudgetExceededError subtype, see its docstring).
            raise BudgetUnknownError(
                "cannot verify today's spend -- cache "
                f"{'never warmed' if self._cached_spend is None else 'stale'} "
                f"for {unguarded_for:.1f}s (bound: {self._max_unguarded:.1f}s); "
                "failing closed"
            )
        return self._cached_spend

    def _kick_background_refresh(self) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            return  # a refresh is already in flight -- don't pile on another

        async def _refresh() -> None:
            try:
                self._cached_spend = await self._spend_reader()
                self._cached_at = self._clock()
            except Exception:
                pass  # best-effort: keep the last known value (or None)

        self._refresh_task = asyncio.ensure_future(_refresh())

    async def warm(self) -> None:
        """Populate the cache once, synchronously -- for worker startup
        ONLY, never from inside `check()`'s hot path. Safe there because it
        runs before any job (and so before any LangGraph fan-out) starts;
        M4's cancellation hazard is a real `await` *inside* the fan-out,
        not one before it (see module docstring). No-op in blocking mode,
        which never needs a warm cache. Best-effort like the background
        refresh it reuses -- a failed warm just leaves the guard cold,
        same bounded-fail-open window as an unwarmed guard already has."""
        if not self._background:
            return
        self._kick_background_refresh()
        if self._refresh_task is not None:
            await self._refresh_task
