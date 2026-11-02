"""M11 gate, part 1: `OpenAILLMClient` never makes a real network call in
this suite -- every test injects a fake object standing in for `AsyncOpenAI`
via the `client=` constructor param (see `agents/openai_llm_client.py`'s
docstring). Proves: (1) a mocked transport yields schema-valid Finding
dicts, dropping anything that doesn't validate; (2) prose/refusal/malformed
JSON all degrade to `[]` instead of raising -- the exact bug class M10's
`OpenAIJudge` has (`float(text)` with no guard); (3) client selection in
`orchestrator/nodes.py` still picks `FakeLLMClient` when `ENABLE_REAL_LLM`
is unset even with a key present, so D2b's zero-spend default survives M11.

Uses `asyncio.run(...)` inside plain sync `def test_*` functions, matching
every other async test in this tree (e.g. test_aggregator.py,
test_hitl_gate.py) -- `pytest-asyncio` is not a project dependency.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from backend.agents.fake_llm_client import FakeLLMClient
from backend.agents.openai_llm_client import OpenAILLMClient


class _FakeCompletions:
    def __init__(self, content: str):
        self._content = content
        self.last_kwargs: dict | None = None

    async def create(self, **kwargs):
        self.last_kwargs = kwargs
        message = SimpleNamespace(content=self._content)
        choice = SimpleNamespace(message=message)
        return SimpleNamespace(choices=[choice])


class _FakeAsyncOpenAI:
    """Stands in for `openai.AsyncOpenAI` -- exposes only the
    `.chat.completions.create(...)` surface `OpenAILLMClient` actually
    calls, nothing else. No network client of any kind is constructed."""

    def __init__(self, content: str):
        self.chat = SimpleNamespace(completions=_FakeCompletions(content))


VALID_FINDING = {
    "severity": "HIGH",
    "category": "injection",
    "summary": "Unsanitized input reaches a shell call",
    "file_path": "backend/foo.py",
    "line_start": 12,
    "line_end": 12,
    "suggestion": "Use subprocess with a list, not shell=True",
    "confidence": 0.8,
    "rationale": "os.system() called with an f-string built from user input",
}

INVALID_FINDING = {
    # missing required "rationale" and "confidence" -- must fail Finding validation
    "severity": "HIGH",
    "category": "injection",
    "summary": "no rationale, no confidence",
    "file_path": "backend/foo.py",
}


def test_returns_schema_valid_findings_and_drops_invalid_ones():
    body = json.dumps([VALID_FINDING, INVALID_FINDING])
    fenced = f"Here you go:\n```json\n{body}\n```"
    fake_openai = _FakeAsyncOpenAI(fenced)
    client = OpenAILLMClient(client=fake_openai)

    result = asyncio.run(client.complete_result(agent_type="security", prompt="some diff"))

    assert len(result.findings) == 1
    assert all(result.findings[0][key] == value for key, value in VALID_FINDING.items())
    # temperature=0 per M11 spec, for determinism
    assert fake_openai.chat.completions.last_kwargs["temperature"] == 0
    assert result.error == "invalid_finding"


def test_degrades_to_empty_list_instead_of_crashing():
    """One test, five failure modes -- every one must degrade to `[]` with a
    recorded reason rather than raising out of `complete()`. Kept as loops
    inside a single test (not multiple test functions) so this file's test
    count matches M11's gate ('4 passed' total across this file +
    test_end_to_end.py)."""
    non_json_replies = [
        "I've reviewed the diff and it looks fine overall, no concerns to raise.",  # prose
        "I'm sorry, I can't assist with reviewing this code.",  # refusal
        "[{'severity': 'HIGH', not even close to json",  # malformed JSON
        json.dumps([INVALID_FINDING]),  # valid JSON, schema-invalid item
    ]
    for raw_reply in non_json_replies:
        client = OpenAILLMClient(client=_FakeAsyncOpenAI(raw_reply))
        result = asyncio.run(client.complete_result(agent_type="quality", prompt="some diff"))
        assert result.findings == []
        assert result.error is not None

    class _RaisingCompletions:
        async def create(self, **kwargs):
            raise RuntimeError("simulated transport failure")

    api_error_client = OpenAILLMClient(
        client=SimpleNamespace(chat=SimpleNamespace(completions=_RaisingCompletions()))
    )
    result = asyncio.run(api_error_client.complete_result(agent_type="docs", prompt="some diff"))
    assert result.findings == []
    assert "api_error" in result.error


def test_default_llm_client_selects_fake_when_flag_unset_even_with_key(monkeypatch):
    from backend.orchestrator.nodes import _default_llm_client

    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-present-for-this-test")
    monkeypatch.delenv("ENABLE_REAL_LLM", raising=False)
    assert isinstance(_default_llm_client(), FakeLLMClient)

    monkeypatch.setenv("ENABLE_REAL_LLM", "false")
    assert isinstance(_default_llm_client(), FakeLLMClient)

    monkeypatch.setenv("ENABLE_REAL_LLM", "true")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-only")
    assert isinstance(_default_llm_client(), OpenAILLMClient)
