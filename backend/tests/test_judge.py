"""Recorded debt #1 (first live-run gate): `OpenAIJudge.score()` did a bare
`float(text)` on the model's reply with no guard -- a worded refusal ("I
cannot score this") raised an uncaught `ValueError` and killed the whole
eval run. This proves the fix: a refusal, a non-numeric reply, and an
out-of-range number all degrade to a valid `JudgeScore` in [0.0, 1.0]
instead of raising.

Same fake-transport pattern as `test_openai_llm_client.py` -- `client=`
stands in for `AsyncOpenAI`, so this makes zero real network calls.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from backend.evaluation.golden_dataset import GoldenCase
from backend.evaluation.judge import OpenAIJudge

CASE = GoldenCase(id="case-1", description="a golden case", diff="+ print(1)", file_paths=["a.py"])


class _FakeCompletions:
    def __init__(self, content: str):
        self._content = content
        self.last_kwargs: dict | None = None

    async def create(self, **kwargs):
        self.last_kwargs = kwargs
        message = SimpleNamespace(content=self._content)
        choice = SimpleNamespace(message=message)
        return SimpleNamespace(choices=[choice])


def _score(reply: str, monkeypatch):
    import openai as openai_module

    completions = _FakeCompletions(reply)
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(openai_module, "AsyncOpenAI", lambda **kwargs: fake_client)

    judge = OpenAIJudge()
    return asyncio.run(judge.score(CASE, [])), completions


def test_worded_refusal_degrades_to_zero_instead_of_raising(monkeypatch):
    result, _ = _score("I cannot score this.", monkeypatch)
    assert result.score == 0.0
    assert "unparseable" in result.rationale


def test_non_numeric_reply_degrades_to_zero_instead_of_raising(monkeypatch):
    result, _ = _score("not a number at all", monkeypatch)
    assert result.score == 0.0
    assert "unparseable" in result.rationale


def test_out_of_range_number_is_clamped_into_0_to_1(monkeypatch):
    result, _ = _score("1.7", monkeypatch)
    assert result.score == 1.0
    assert "clamped" in result.rationale

    result, _ = _score("-0.3", monkeypatch)
    assert result.score == 0.0
    assert "clamped" in result.rationale


def test_valid_score_passes_through_and_uses_temperature_zero(monkeypatch):
    result, completions = _score("0.75", monkeypatch)
    assert result.score == 0.75
    assert result.rationale == "OpenAI LLM-as-judge"
    assert completions.last_kwargs["temperature"] == 0
