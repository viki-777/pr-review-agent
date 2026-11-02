"""M10 gate: golden-set evaluation + regression gate.

Runs offline against the deterministic `FakeLLMClient`/`FakeJudge` seam
(D2b) — no OpenAI call, no DB write (telemetry is stubbed for every test by
`conftest.py`'s autouse fixture; this suite never sets USES_LIVE_SPINE).
"""
from __future__ import annotations

import asyncio

from backend.evaluation.golden_dataset import (
    BASELINE_PROMPT_VERSION,
    DEGRADED_PROMPT_VERSION,
    GOLDEN_CASES,
)
from backend.evaluation.judge import FakeJudge, mean_score, run_golden_set
from backend.evaluation.regression_gate import check_regression


def test_golden_set_produces_a_judge_score_for_every_case():
    """(1) Running the golden set produces a judge score for every case."""
    scores = asyncio.run(run_golden_set(BASELINE_PROMPT_VERSION, FakeJudge()))

    assert len(scores) == len(GOLDEN_CASES)
    scored_ids = {s.case_id for s in scores}
    assert scored_ids == {c.id for c in GOLDEN_CASES}
    for s in scores:
        assert 0.0 <= s.score <= 1.0

    # Baseline prompt version was scripted to match every expected finding —
    # sanity-check the judge itself isn't trivially broken before trusting
    # the regression test below.
    assert mean_score(scores) == 1.0


def test_degraded_prompt_version_is_blocked_by_the_regression_gate():
    """(2) Swapping in a deliberately worse prompt version causes the
    regression gate to report `blocked` — asserted on the gate function's
    return value, not merely that a score changed."""
    judge = FakeJudge()
    baseline_scores = asyncio.run(run_golden_set(BASELINE_PROMPT_VERSION, judge))
    degraded_scores = asyncio.run(run_golden_set(DEGRADED_PROMPT_VERSION, judge))

    baseline_mean = mean_score(baseline_scores)
    degraded_mean = mean_score(degraded_scores)
    assert degraded_mean < baseline_mean  # the scores did change...

    gate_result = check_regression(baseline_mean, degraded_mean)
    assert gate_result.status == "blocked"  # ...and the gate function says so explicitly

    # A prompt version that doesn't regress must not be blocked.
    assert check_regression(baseline_mean, baseline_mean).status == "pass"
