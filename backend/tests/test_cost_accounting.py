"""Cost-accounting defect (first live run against a real OpenAI key):
`base_agent.py`'s `llm.call` event was emitted with hardcoded literals --
`model="fake-deterministic"`, `cost_usd=0.0` -- written back when
`FakeLLMClient` was the only implementation and never updated once M11 added
`OpenAILLMClient`. A review whose findings were unmistakably written by a
real model still recorded `model=fake-deterministic, cost_usd=0.000000`.
Three consequences, the worst being that `BudgetGuard` reads today's spend
from `agent_health_1m` (which aggregates `agent_events.cost_usd`) -- it
could never see real spend, so `DAILY_BUDGET_USD` could never trigger.

This proves the fix end to end: a real-shaped (mocked) OpenAI response
produces an `llm.call` event carrying the real model, real token counts,
and a cost matching the priced arithmetic -- through the actual
`BaseAgent.review()` path a specialist runs in production, not just
`OpenAILLMClient.complete()` in isolation (test_openai_llm_client.py
already covers that). No real network call of any kind: `client=` stands
in for `AsyncOpenAI`, same pattern as test_openai_llm_client.py.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import backend.agents.base_agent as base_agent_module
from backend.agents.fake_llm_client import FakeLLMClient
from backend.agents.openai_llm_client import (
    _GPT4O_MINI_INPUT_USD_PER_1M,
    _GPT4O_MINI_OUTPUT_USD_PER_1M,
    OpenAILLMClient,
)
from backend.agents.security_agent import SecurityAgent


class _FakeCompletions:
    def __init__(self, content: str, prompt_tokens: int, completion_tokens: int):
        self._content = content
        self._usage = SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )

    async def create(self, **kwargs):
        message = SimpleNamespace(content=self._content)
        choice = SimpleNamespace(message=message)
        return SimpleNamespace(choices=[choice], usage=self._usage)


def _recorder(monkeypatch) -> list[dict]:
    """Replaces the autouse noop stub with one that captures every
    emit_agent_event call's kwargs, so this test can inspect the actual
    `llm.call` event base_agent.review() emits."""
    calls: list[dict] = []

    async def _record(review_id, agent, event_type, **kwargs):
        calls.append({"event_type": event_type, **kwargs})

    monkeypatch.setattr(base_agent_module, "emit_agent_event", _record)
    return calls


def test_real_llm_call_event_carries_real_model_tokens_and_priced_cost(monkeypatch):
    calls = _recorder(monkeypatch)

    prompt_tokens, completion_tokens = 1000, 200
    fake_openai = SimpleNamespace(
        chat=SimpleNamespace(
            completions=_FakeCompletions("[]", prompt_tokens, completion_tokens)
        )
    )
    client = OpenAILLMClient(client=fake_openai, model="gpt-4o-mini")
    agent = SecurityAgent(client)

    asyncio.run(agent.review(uuid.uuid4(), "diff --git a/x.py b/x.py\n+pass\n", ["x.py"]))

    llm_events = [c for c in calls if c["event_type"] == "llm.call"]
    assert len(llm_events) == 1
    event = llm_events[0]

    expected_cost = (
        prompt_tokens / 1_000_000 * _GPT4O_MINI_INPUT_USD_PER_1M
        + completion_tokens / 1_000_000 * _GPT4O_MINI_OUTPUT_USD_PER_1M
    )

    # The load-bearing assertions -- these are exactly what the hardcoded
    # literals ("fake-deterministic", 0.0) could never satisfy. Verified by
    # hand: reverting base_agent.py's llm.call emit_agent_event call to
    # `model="fake-deterministic", cost_usd=0.0` makes this test fail on
    # both the model and cost_usd asserts below; restoring the fix (reading
    # `self._llm.last_usage`) makes it pass again.
    assert event["model"] == "gpt-4o-mini"
    assert event["model"] != "fake-deterministic"
    assert event["tokens_in"] == prompt_tokens
    assert event["tokens_out"] == completion_tokens
    assert event["cost_usd"] == expected_cost
    assert event["cost_usd"] > 0.0


def test_fake_llm_client_records_itself_honestly_not_as_a_real_model(monkeypatch):
    calls = _recorder(monkeypatch)

    agent = SecurityAgent(FakeLLMClient({"security": []}))
    asyncio.run(agent.review(uuid.uuid4(), "diff --git a/x.py b/x.py\n+pass\n", ["x.py"]))

    llm_events = [c for c in calls if c["event_type"] == "llm.call"]
    assert len(llm_events) == 1
    event = llm_events[0]

    # Genuinely free, so it says so -- distinct from a real client silently
    # under-reporting. Never claims to be gpt-4o-mini or any other real model.
    assert event["model"] == "fake-deterministic"
    assert event["cost_usd"] == 0.0
    assert event["tokens_in"] == 0
    assert event["tokens_out"] == 0


def test_token_to_usd_arithmetic_is_priced_correctly():
    """Confirms the arithmetic directly, independent of the event plumbing:
    a known token count maps to the expected USD figure at the documented
    gpt-4o-mini rates ($0.15 / 1M input, $0.60 / 1M output)."""
    fake_openai = SimpleNamespace(
        chat=SimpleNamespace(completions=_FakeCompletions("[]", 1_000_000, 1_000_000))
    )
    client = OpenAILLMClient(client=fake_openai, model="gpt-4o-mini")

    result = asyncio.run(client.complete_result(agent_type="security", prompt="x"))

    # 1M input tokens -> exactly $0.15; 1M output tokens -> exactly $0.60.
    assert result.usage.cost_usd == 0.75
