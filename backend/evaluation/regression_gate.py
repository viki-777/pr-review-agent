"""M10 (design doc 9 Evaluation): blocks CI when a candidate prompt version's
judge score is worse than the current baseline's. Pure function, no I/O —
mirrors `aggregator.py`'s "merges data, not prose" shape.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class GateResult:
    status: Literal["pass", "blocked"]
    baseline_score: float
    candidate_score: float
    reason: str


def check_regression(baseline_score: float, candidate_score: float, tolerance: float = 0.0) -> GateResult:
    """Blocked iff candidate scored worse than baseline (beyond `tolerance`,
    a noise allowance for a real judge; 0.0 for the deterministic FakeJudge
    since it produces exact fractions, not noisy LLM scores).

    ponytail: single scalar in, single scalar out — no per-category
    breakdown, no statistical significance test. Good enough to prove the
    gate blocks a strictly-worse prompt version; revisit if a real judge's
    score turns out noisy enough for false positives.
    """
    blocked = candidate_score < baseline_score - tolerance
    status: Literal["pass", "blocked"] = "blocked" if blocked else "pass"
    reason = (
        f"candidate score {candidate_score:.3f} is below baseline {baseline_score:.3f} "
        f"(tolerance {tolerance:.3f})"
        if blocked
        else f"candidate score {candidate_score:.3f} meets baseline {baseline_score:.3f}"
    )
    return GateResult(status=status, baseline_score=baseline_score, candidate_score=candidate_score, reason=reason)
