"""M5 gate: specialists + aggregator = one review.

Runs real specialist agents (SecurityAgent/QualityAgent/TestsAgent/DocsAgent)
against a deterministic FakeLLMClient (D2: $0 budget, no real LLM call ever)
and proves the aggregator's dedup + overall_confidence behaviour.
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest

import backend.agents.base_agent as base_agent_module
from backend.agents.aggregator import aggregate_findings
from backend.agents.docs_agent import DocsAgent
from backend.agents.fake_llm_client import FakeLLMClient
from backend.agents.quality_agent import QualityAgent
from backend.agents.security_agent import SecurityAgent
from backend.agents.tests_agent import TestsAgent
from backend.models.findings import Finding


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch):
    """Follows M1/M4's pattern: this suite is about Finding/aggregator
    logic, not telemetry, so stub emit_agent_event rather than touch the
    live agent_events spine."""

    async def _noop(*args, **kwargs):
        return uuid.uuid4()

    monkeypatch.setattr(base_agent_module, "emit_agent_event", _noop)


def _finding(**overrides) -> dict:
    base = {
        "severity": "MEDIUM",
        "category": "style",
        "summary": "example finding",
        "file_path": "backend/app.py",
        "line_start": 10,
        "line_end": 10,
        "confidence": 0.5,
        "rationale": "example rationale",
    }
    base.update(overrides)
    if "line_start" in overrides and "line_end" not in overrides:
        base["line_end"] = overrides["line_start"]
    return base


def test_distinct_defects_on_same_line_are_preserved():
    """An unrelated style finding must not erase a security defect."""
    review_id = uuid.uuid4()
    client = FakeLLMClient(
        {
            "security": [_finding(category="injection", confidence=0.6, summary="maybe sqli")],
            "quality": [_finding(category="style", confidence=0.9, summary="definitely a smell")],
        }
    )

    async def _run():
        security = await SecurityAgent(client).review(review_id, "diff", [])
        quality = await QualityAgent(client).review(review_id, "diff", [])
        return security + quality

    all_findings = asyncio.run(_run())
    assert len(all_findings) == 2  # both agents did raise, before dedup

    result = aggregate_findings(all_findings)
    assert len(result["findings"]) == 2
    assert {f.category for f in result["findings"]} == {"injection", "style"}


def test_merged_review_is_valid_json_spanning_multiple_agent_types():
    """(2) All four specialists run; the merged output is a single valid
    review JSON containing findings from more than one agent_type."""
    review_id = uuid.uuid4()
    client = FakeLLMClient(
        {
            "security": [_finding(file_path="backend/auth.py", line_start=42, confidence=0.8)],
            "tests": [
                _finding(
                    category="missing-test",
                    file_path="backend/tests/test_auth.py",
                    line_start=1,
                    confidence=0.7,
                )
            ],
            "docs": [],
            "quality": [],
        }
    )

    async def _run():
        agents = [SecurityAgent(client), QualityAgent(client), TestsAgent(client), DocsAgent(client)]
        results = await asyncio.gather(*(a.review(review_id, "diff", []) for a in agents))
        return [f for sub in results for f in sub]

    all_findings = asyncio.run(_run())
    result = aggregate_findings(all_findings)

    payload = {
        "findings": [f.model_dump(mode="json") for f in result["findings"]],
        "overall_confidence": result["overall_confidence"],
    }
    # Round-trips through real JSON — proves it's actually valid, not just
    # a Python dict that happens to look serializable.
    reloaded = json.loads(json.dumps(payload))

    assert len(reloaded["findings"]) == 2
    agent_types = {f["agent_type"] for f in reloaded["findings"]}
    assert len(agent_types) > 1
    assert agent_types == {"security", "tests"}


def test_overall_confidence_present_and_correctly_derived():
    """(3) overall_confidence is present and is the mean of the merged
    (post-dedup) findings' confidences."""
    findings = [
        Finding(**_finding(agent_type="security", file_path="a.py", line_start=1, confidence=0.6)),
        Finding(**_finding(agent_type="quality", file_path="b.py", line_start=2, confidence=0.8)),
        Finding(**_finding(agent_type="docs", file_path="c.py", line_start=3, confidence=1.0)),
    ]

    result = aggregate_findings(findings)

    assert "overall_confidence" in result
    assert result["overall_confidence"] == round((0.6 + 0.8 + 1.0) / 3, 3)
