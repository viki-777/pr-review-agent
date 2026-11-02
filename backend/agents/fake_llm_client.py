"""Deterministic stand-in for a real LLM client (D2: DAILY_BUDGET_USD=0 —
no real OpenAI calls anywhere this milestone, tests or demo). Implements
`base_agent.LLMClient` so a real client can drop in later behind the same
seam without touching any specialist.

ponytail: no retry/timeout/prompt-templating here — those are M8 and a real
model integration, both premature while every call is scripted and free.
"""
from __future__ import annotations

from backend.agents.base_agent import LLMUsage
from backend.models.results import CompletionResult


class FakeLLMClient:
    async def complete_result(self, *, agent_type: str, prompt: str):
        return CompletionResult(findings=list(self._scripted.get(agent_type, [])),
            usage=LLMUsage("fake-deterministic", 0, 0, 0.0), simulated=True)

    def __init__(self, scripted: dict[str, list[dict]] | None = None):
        """`scripted` maps agent_type -> the raw finding dicts that agent's
        `complete()` call returns. Missing keys return no findings."""
        self._scripted = scripted or {}
        self.last_usage: LLMUsage | None = None

    async def complete(self, *, agent_type: str, prompt: str) -> list[dict]:
        # Honest, not fake-honest: this call really does cost nothing, so
        # it reports its own identity and a real zero -- the M11 bug was a
        # *real* client (OpenAILLMClient) claiming this same literal.
        self.last_usage = LLMUsage(
            model="fake-deterministic", tokens_in=0, tokens_out=0, cost_usd=0.0
        )
        return list(self._scripted.get(agent_type, []))
