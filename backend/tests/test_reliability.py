"""M8 gate: reliability (retry, circuit breaker) + economics (BudgetGuard).

All tests are self-contained -- no live DB, no real network. `retry.py`/
`circuit_breaker.py`/`BudgetGuard` take injectable `sleep`/`clock`
callables specifically so backoff and staleness never have to be waited
through for real (the suite already has one timing flake, M4's concurrency
test -- this file adds none), with one exception: the GitHubReviewClient
composition test below does one real (short, local) `asyncio.sleep` via
retry.py's default backoff, since it's proving the real client's default
wiring, not retry.py in isolation.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from backend.economics.budget import BudgetExceededError, BudgetGuard
from backend.integrations.github_client import GitHubReviewClient
from backend.reliability.circuit_breaker import CircuitBreaker, CircuitOpenError
from backend.reliability.retry import retry_with_backoff


class _FlakyCall:
    """Fails with `exc` for the first `fail_times` calls, then succeeds."""

    def __init__(self, exc: type[BaseException], fail_times: int):
        self._exc = exc
        self._fail_times = fail_times
        self.calls = 0

    async def __call__(self):
        self.calls += 1
        if self.calls <= self._fail_times:
            raise self._exc("simulated timeout")
        return "ok"


class _SpyLLMClient:
    """Stands in for base_agent.py's `LLMClient` -- records whether it was
    ever invoked, so test 3 can assert the call was *prevented*, not merely
    that some flag flipped."""

    def __init__(self):
        self.called = False

    async def complete(self, *, agent_type: str, prompt: str) -> list[dict]:
        self.called = True
        return [{"severity": "LOW", "category": "x", "summary": "x",
                  "file_path": "x.py", "confidence": 0.5}]


def test_simulated_timeout_triggers_retry_with_backoff():
    """A call that raises TimeoutError twice then succeeds must be retried,
    not given up on after one failure -- and must not sleep for real."""

    async def _run():
        flaky = _FlakyCall(asyncio.TimeoutError, fail_times=2)
        sleeps: list[float] = []

        async def _fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)  # record backoff, don't actually wait

        result = await retry_with_backoff(
            flaky, attempts=3, base_delay=0.01, sleep=_fake_sleep
        )
        return result, flaky.calls, sleeps

    result, calls, sleeps = asyncio.run(_run())
    assert result == "ok"
    assert calls == 3  # 2 failures + 1 success
    assert sleeps == [0.01, 0.02]  # exponential backoff, never real time


def test_circuit_breaker_opens_after_n_consecutive_failures_and_fails_fast():
    """After `failure_threshold` consecutive failures the breaker must open
    and reject the next call *without invoking it* -- fail fast, not fail
    slow."""

    async def _run():
        always_fails = _FlakyCall(ConnectionError, fail_times=999)
        clock = {"t": 0.0}
        breaker = CircuitBreaker(
            failure_threshold=3, reset_timeout=30.0, clock=lambda: clock["t"]
        )

        for _ in range(3):
            with pytest.raises(ConnectionError):
                await breaker.call(always_fails)

        assert breaker.is_open
        calls_before = always_fails.calls

        with pytest.raises(CircuitOpenError):
            await breaker.call(always_fails)

        return calls_before, always_fails.calls

    calls_before, calls_after = asyncio.run(_run())
    assert calls_before == 3
    assert calls_after == calls_before  # the 4th call never reached the function


def test_budget_guard_blocks_the_next_llm_call_before_it_is_made():
    """Simulating a daily spend already over the cap must prevent the LLM
    call outright -- assert the client was never invoked, not that
    BudgetGuard merely raised somewhere unrelated to the call site."""

    async def _run():
        async def _over_cap_spend() -> float:
            return 5.00  # already over the $1.00 cap

        guard = BudgetGuard(daily_cap_usd=1.00, spend_reader=_over_cap_spend)
        client = _SpyLLMClient()

        async def _guarded_specialist_call():
            await guard.check()  # must raise before the line below runs
            return await client.complete(agent_type="security", prompt="diff")

        with pytest.raises(BudgetExceededError):
            await _guarded_specialist_call()

        return client.called

    called = asyncio.run(_run())
    assert called is False


def test_budget_guard_bounds_the_cold_cache_window():
    """BLOCKING #1: a cold guard (cache never warmed) must fail OPEN only
    within a bounded window and fail CLOSED once that bound is exceeded --
    the fix for "44 of 200 calls pass unguarded before the cache first
    warms" with no bound at all. Uses an injectable clock, not a real
    sleep, to prove the bound deterministically.

    Must FAIL against the pre-fix implementation, which returns
    `cached_spend=None` forever while cold and never raises -- verified
    below by asserting the second check() raises."""

    async def _run():
        clock = {"t": 0.0}
        hang_forever = asyncio.Event()  # never set -- spend_reader never resolves

        async def _never_resolves() -> float:
            await hang_forever.wait()
            return 0.0  # unreached

        guard = BudgetGuard(
            daily_cap_usd=1.00,
            spend_reader=_never_resolves,
            background=True,
            cache_ttl=1.0,
            max_unguarded_seconds=1.0,
            clock=lambda: clock["t"],
        )

        # Still within the bound: cold cache fails open (documented,
        # bounded gap), same shape as the pre-fix behaviour.
        await guard.check()  # must not raise

        clock["t"] = 1.5  # past max_unguarded_seconds, cache still cold

        with pytest.raises(BudgetExceededError):
            await guard.check()

    asyncio.run(_run())


def test_budget_guard_fails_closed_after_sustained_spend_reader_failure():
    """BLOCKING #1: a guard that WAS warm, but whose spend_reader then
    fails on every subsequent background refresh (simulated DB outage),
    must fail CLOSED once the cached value is older than the bound -- the
    fix for "50/50 calls passed through a simulated 2.5s outage, with no
    bound at all."

    Must FAIL against the pre-fix implementation, which keeps returning
    the last cached value (or None) forever regardless of how long
    spend_reader has been failing -- verified below."""

    async def _run():
        clock = {"t": 0.0}
        reader_state = {"fail": False}

        async def _reader() -> float:
            if reader_state["fail"]:
                raise ConnectionError("simulated DB outage")
            return 0.0  # under the cap

        guard = BudgetGuard(
            daily_cap_usd=1.00,
            spend_reader=_reader,
            background=True,
            cache_ttl=1.0,
            max_unguarded_seconds=2.0,
            clock=lambda: clock["t"],
        )

        # Warm the cache for real via the guard's own refresh path (not by
        # poking private state) -- spend_reader succeeds while healthy.
        guard._kick_background_refresh()
        await guard._refresh_task
        await guard.check()  # warm, under cap -- must not raise

        reader_state["fail"] = True  # DB goes down from here on
        clock["t"] = 2.5  # past max_unguarded_seconds since the last good read

        with pytest.raises(BudgetExceededError):
            await guard.check()

    asyncio.run(_run())


def test_specialist_past_the_guard_window_does_not_silently_return_a_clean_review():
    """Cross-milestone regression (whole-suite-only failure): once
    `_budget_guard`'s `max_unguarded_seconds` window elapses with no
    confirmed spend read, `BudgetGuard.check()` fails closed and
    `BaseAgent.review()` catches that per D3 -- but the specialist must
    still make that distinguishable from a review that actually ran and
    found nothing, not silently return `findings == []` with an
    indistinguishable outcome. Wires a real `BaseAgent` subclass to a
    guard whose window has already elapsed (via an injectable clock, no
    real sleep) and asserts:

    1. the LLM is never called (fail closed still holds -- no unbounded
       fail-open regression),
    2. `span.end`'s outcome is `budget_unknown`, not `ok` (not silent) and
       not `budget_exceeded` (not conflated with a genuine over-cap read
       -- M8 VERIFY's flagged conflation).

    Must FAIL against the pre-fix code: base_agent.py only ever recorded
    `outcome="budget_exceeded"` for this case (no `budget_unknown` outcome
    existed), so assert #2 below fails pre-fix."""
    import backend.agents.base_agent as base_agent_module
    from backend.agents.base_agent import BaseAgent

    async def _never_resolves() -> float:
        await asyncio.Event().wait()
        return 0.0  # unreached

    clock = {"t": 0.0}
    guard = BudgetGuard(
        daily_cap_usd=1.00,
        spend_reader=_never_resolves,
        background=True,
        cache_ttl=5.0,
        max_unguarded_seconds=5.0,
        clock=lambda: clock["t"],
    )

    class _Agent(BaseAgent):
        agent_type = "security"

    async def _run():
        recorded = []

        async def _record(review_id, agent, event_type, **kwargs):
            recorded.append((agent, event_type, kwargs))

        client = _SpyLLMClient()
        agent = _Agent(client)

        old_guard = base_agent_module._budget_guard
        old_emit = base_agent_module.emit_agent_event
        base_agent_module._budget_guard = guard
        base_agent_module.emit_agent_event = _record
        try:
            clock["t"] = 5.1  # past max_unguarded_seconds, cache never warmed
            findings = await agent.review(uuid.uuid4(), "some diff", ["x.py"])
        finally:
            base_agent_module._budget_guard = old_guard
            base_agent_module.emit_agent_event = old_emit

        return findings, client.called, recorded

    findings, called, recorded = asyncio.run(_run())

    assert findings == []
    assert called is False  # fail closed still holds -- LLM never invoked

    ends = [r for r in recorded if r[1] == "span.end"]
    assert len(ends) == 1
    assert ends[0][2]["outcome"] == "budget_unknown"


def test_github_timeout_does_not_blindly_repeat_a_post():
    import httpx
    from backend.integrations.github_client import AmbiguousPost
    requests=[]
    def handler(request):
        requests.append(request)
        raise httpx.TimeoutException("uncertain",request=request)
    client=GitHubReviewClient(token="fake",transport=httpx.MockTransport(handler))
    with pytest.raises(AmbiguousPost):
        asyncio.run(client.post_review("acme/repo",7,"body"))
    assert len(requests)==1
