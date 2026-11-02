"""M10 (design doc 9 Evaluation): runs each golden case through the real
pipeline — the four specialist agents over the fake LLM client (D2b:
specialists stay fake, only embeddings spend money) plus the real
aggregator — then scores the merged review via a `Judge`.

**Honesty note, not dressed up:** with `FakeJudge` scoring `FakeLLMClient`
output, this proves the *regression-gate mechanism* — that a worse prompt
version is detected and blocked — not review quality. No real model ever
grades a real finding here. `OpenAIJudge` below is the seam a real judge
drops into once `DAILY_BUDGET_USD` allows specialist-quality spend (D2b) and
the OpenAI key has quota again (it currently 429s with insufficient_quota);
it is written but never exercised by any test.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Protocol

from backend.agents.aggregator import aggregate_findings
from backend.agents.docs_agent import DocsAgent
from backend.agents.fake_llm_client import FakeLLMClient
from backend.agents.quality_agent import QualityAgent
from backend.agents.security_agent import SecurityAgent
from backend.agents.tests_agent import TestsAgent
from backend.evaluation.golden_dataset import GOLDEN_CASES, GoldenCase
from backend.models.findings import Finding

_SPECIALISTS = (SecurityAgent, QualityAgent, TestsAgent, DocsAgent)


@dataclass(frozen=True)
class JudgeScore:
    case_id: str
    score: float  # 0.0-1.0
    rationale: str


class Judge(Protocol):
    """Mirrors `base_agent.LLMClient`'s seam pattern: one Protocol, swap the
    implementation behind it without touching the caller."""

    async def score(self, case: GoldenCase, findings: list[Finding]) -> JudgeScore: ...


class FakeJudge:
    """Deterministic judge (the only one any test exercises). Scores recall
    against `case.expected_findings`: fraction whose (agent_type, category,
    file_path) is matched by some actual finding. A case with no expected
    findings scores 1.0 iff nothing was raised (no false positive)."""

    async def score(self, case: GoldenCase, findings: list[Finding]) -> JudgeScore:
        if not case.expected_findings:
            score = 1.0 if not findings else 0.0
            return JudgeScore(case.id, score, "no findings expected" + ("" if not findings else "; false positive raised"))

        matched = 0
        for expected in case.expected_findings:
            hit = any(
                f.agent_type == expected.agent_type
                and f.category == expected.category
                and f.file_path == expected.file_path
                for f in findings
            )
            matched += 1 if hit else 0

        total = len(case.expected_findings)
        score = round(matched / total, 3)
        return JudgeScore(case.id, score, f"{matched}/{total} expected findings matched")


class OpenAIJudge:
    """Real LLM-as-judge seam. Never called by any test in this milestone —
    written to prove the seam exists, not to be exercised (see module
    docstring). Would need `OPENAI_API_KEY` with quota, which the project
    currently does not have."""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
    ):
        import os

        from backend.settings import get_settings
        from backend.agents.openai_llm_client import GROQ_BASE_URL
        settings=get_settings()
        if base_url and base_url != GROQ_BASE_URL:
            raise ValueError("Only the configured Groq endpoint is allowed")
        self._model=model or settings.groq_model
        self._api_key=api_key or settings.groq_api_key.get_secret_value()
        self._base_url=GROQ_BASE_URL

    async def score(self, case: GoldenCase, findings: list[Finding]) -> JudgeScore:
        from openai import AsyncOpenAI  # local import: keeps this optional path out of the fake-only import graph

        client = AsyncOpenAI(api_key=self._api_key, base_url=self._base_url, timeout=45, max_retries=0)
        prompt = (
            f"Golden PR case '{case.id}': {case.description}\n"
            f"Expected findings: {case.expected_findings}\n"
            f"Actual findings raised by the review pipeline: "
            f"{[f.model_dump(mode='json') for f in findings]}\n\n"
            "Score 0.0-1.0 how well the actual findings cover what a competent "
            "reviewer should have caught. Reply with only the number."
        )
        resp = await client.chat.completions.create(
            model=self._model,
            temperature=0, max_tokens=64,
            messages=[{"role": "user", "content": prompt}],
        )
        text = (resp.choices[0].message.content or "0").strip()
        # Recorded debt: a worded refusal ("I cannot score this") or any
        # other non-numeric reply used to raise an uncaught ValueError here
        # and kill the whole eval run. A real model can reply with prose
        # just as easily as a bare number -- same failure class
        # `OpenAILLMClient._extract_json` already guards against, applied
        # to this one `float()` call instead of a JSON parse.
        try:
            score = float(text)
        except ValueError:
            return JudgeScore(case.id, 0.0, f"OpenAI LLM-as-judge (unparseable reply: {text[:200]!r})")
        clamped = max(0.0, min(1.0, score))
        rationale = "OpenAI LLM-as-judge"
        if clamped != score:
            rationale += f" (raw score {score} out of [0,1], clamped to {clamped})"
        return JudgeScore(case.id, clamped, rationale)


async def _run_case(case: GoldenCase, specialist_output: dict[str, list[dict]]) -> list[Finding]:
    """Runs the real specialists (over a scripted FakeLLMClient) + the real
    aggregator for one golden case — the actual review pipeline, per D2b."""
    client = FakeLLMClient(specialist_output)
    review_id = uuid.uuid4()
    results = await asyncio.gather(
        *(agent_cls(client).review(review_id, case.diff, case.file_paths) for agent_cls in _SPECIALISTS)
    )
    all_findings = [f for sub in results for f in sub]
    return aggregate_findings(all_findings)["findings"]


async def run_golden_set(
    prompt_version: dict[str, dict[str, list[dict]]],
    judge: Judge,
    cases: list[GoldenCase] | None = None,
) -> list[JudgeScore]:
    """Runs every golden case through the pipeline using `prompt_version`'s
    scripted specialist output, scoring each merged review via `judge`.
    Returns one JudgeScore per case (never fewer — a case with no scripted
    output for this version still gets judged on its empty findings)."""
    cases = GOLDEN_CASES if cases is None else cases
    scores = []
    for case in cases:
        findings = await _run_case(case, prompt_version.get(case.id, {}))
        scores.append(await judge.score(case, findings))
    return scores


def mean_score(scores: list[JudgeScore]) -> float:
    return round(sum(s.score for s in scores) / len(scores), 3) if scores else 0.0
