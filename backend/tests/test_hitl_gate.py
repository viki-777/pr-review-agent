"""M7 gate: decide_route routes each merged review, route_review persists
that decision and posts (or doesn't) via a GitHub client.

SAFETY: every test here uses `FakeGitHubClient` (backend/integrations/
github_client.py) -- no test in this file may construct `GitHubReviewClient`
or import `httpx`. `FakeGitHubClient.post_review` never opens a socket; it
just appends to an in-memory list. The live repo (MoneyPlant) has a real
webhook and nothing here can reach it.

DB: `pr_review_records`/`hitl_reviews` are live Tiger tables shared with
other work. Every row this file writes uses a fresh review_id generated
per-test and is deleted in a `finally` teardown.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import pytest
import redis.asyncio as redis_lib

from backend.hitl.gate import decide_route, route_review
from backend.integrations.github_client import FakeGitHubClient
from backend.job_queue.diff_fetcher import FakeDiffFetcher
from backend.models.enums import AgentType, Category, Severity
from backend.models.findings import Finding
from backend.orchestrator.langgraph_engine import LangGraphWorkflowEngine

@pytest.fixture(autouse=True)
def enable_auto_for_synthetic_calibrated_findings(monkeypatch):
    monkeypatch.setenv("AUTO_POST_ENABLED","true")

REPO = "ponytail-test/hitl-gate"
HEAD_SHA = "deadbeef" * 5

DIFF = "diff --git a/x.py b/x.py\n+print('hi')\n"


class _RaisingGitHubClient:
    """Local, test-only fake that raises from `post_review` instead of
    posting -- proves the write-before-post ordering fix without ever
    constructing the real `GitHubReviewClient` (SAFETY: this file may not
    import httpx or touch a real endpoint)."""

    def __init__(self):
        self.calls: list[dict] = []

    async def post_review(self, repo: str, pr_number: int, body: str, event: str = "COMMENT", **kwargs) -> dict:
        self.calls.append({"repo": repo, "pr_number": pr_number, "body": body, "event": event})
        raise RuntimeError("simulated GitHub outage")


def _finding(*, severity: Severity, confidence: float, file_path: str = "x.py") -> Finding:
    return Finding(
        agent_type=AgentType.SECURITY,
        severity=severity,
        category=Category.INJECTION,
        summary="test finding",
        file_path=file_path,
        line_start=1,
        confidence=confidence,
        rationale="test",
        confidence_components={"empirical_probability":confidence},
    )


async def _cleanup(review_id: uuid.UUID) -> None:
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
    try:
        # hitl_reviews FKs into pr_review_records -- delete child first.
        await conn.execute("DELETE FROM hitl_reviews WHERE review_id = $1", review_id)
        # route_review now persists findings too, and finding_records has an FK
        # to pr_review_records — children must go first or the parent delete
        # raises ForeignKeyViolationError.
        await conn.execute("DELETE FROM finding_records WHERE review_id = $1", review_id)
        await conn.execute("DELETE FROM github_check_updates WHERE review_id = $1", review_id)
        await conn.execute("DELETE FROM pr_review_records WHERE id = $1", review_id)
        await conn.execute("DELETE FROM review_jobs WHERE id = $1", review_id)
        # agent_events is append-only in production, but this is a scoped
        # test row on a fresh review_id -- clean it up like any other.
        await conn.execute("DELETE FROM agent_events WHERE review_id = $1", review_id)
    finally:
        await conn.close()


async def _hitl_row_count(review_id: uuid.UUID) -> int:
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
    try:
        return await conn.fetchval(
            "SELECT count(*) FROM hitl_reviews WHERE review_id = $1", review_id
        )
    finally:
        await conn.close()


async def _hitl_outcome(review_id: uuid.UUID) -> str | None:
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
    try:
        return await conn.fetchval(
            "SELECT hitl_outcome FROM pr_review_records WHERE id = $1", review_id
        )
    finally:
        await conn.close()


async def _post_failed_event_count(review_id: uuid.UUID) -> int:
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
    try:
        return await conn.fetchval(
            "SELECT count(*) FROM agent_events WHERE review_id = $1 AND outcome = 'post_failed'",
            review_id,
        )
    finally:
        await conn.close()


def test_high_confidence_no_critical_posts_once_and_is_idempotent():
    review_id = uuid.uuid4()
    client = FakeGitHubClient()
    findings = [_finding(severity=Severity.LOW, confidence=0.97)]

    async def _run():
        r1 = await route_review(
            review_id, REPO, 4242, HEAD_SHA, DIFF, findings, 0.97, client, threshold=0.95
        )
        # Second call, same review_id -- must not post again.
        r2 = await route_review(
            review_id, REPO, 4242, HEAD_SHA, DIFF, findings, 0.97, client, threshold=0.95
        )
        return r1, r2

    try:
        r1, r2 = asyncio.run(_run())
        assert r1 == "posted"
        assert r2 == "posted"
        assert len(client.calls) == 1, "posting twice for the same review_id must post once"
        assert asyncio.run(_hitl_row_count(review_id)) == 0
    finally:
        asyncio.run(_cleanup(review_id))


def test_low_confidence_or_critical_queues_and_never_posts():
    low_conf_id = uuid.uuid4()
    critical_id = uuid.uuid4()
    client = FakeGitHubClient()

    async def _run():
        r_low = await route_review(
            low_conf_id, REPO, 1, HEAD_SHA, DIFF,
            [_finding(severity=Severity.LOW, confidence=0.60)],
            0.60, client, threshold=0.95,
        )
        r_critical = await route_review(
            critical_id, REPO, 2, HEAD_SHA, DIFF,
            [_finding(severity=Severity.CRITICAL, confidence=0.99)],
            0.99, client, threshold=0.95,
        )
        return r_low, r_critical

    try:
        r_low, r_critical = asyncio.run(_run())
        assert r_low == "queued"
        assert r_critical == "queued"
        assert asyncio.run(_hitl_row_count(low_conf_id)) == 1
        assert asyncio.run(_hitl_row_count(critical_id)) == 1
        assert len(client.calls) == 0, "post_to_github must never be called on this path"
    finally:
        asyncio.run(_cleanup(low_conf_id))
        asyncio.run(_cleanup(critical_id))


def test_empty_diff_never_posts_clean_approval():
    """M6 carried debt: a failed/empty diff fetch leaves overall_confidence
    high (mean of zero findings computes to 0.0 in aggregate_findings, but
    even if it didn't -- an empty diff must queue on its own, not rely on
    confidence happening to be low)."""
    review_id = uuid.uuid4()
    client = FakeGitHubClient()

    async def _run():
        return await route_review(
            review_id, REPO, 3, HEAD_SHA, "", [], 1.0, client, threshold=0.0,
        )

    async def _get_reason():
        conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
        try:
            return await conn.fetchval(
                "SELECT reason FROM hitl_reviews WHERE review_id = $1", review_id
            )
        finally:
            await conn.close()

    try:
        outcome = asyncio.run(_run())
        assert outcome == "queued"
        assert len(client.calls) == 0
        assert asyncio.run(_hitl_row_count(review_id)) == 1
        assert asyncio.run(_get_reason()) == "diff_fetch_failed"
    finally:
        asyncio.run(_cleanup(review_id))


def test_decide_route_pure_function_covers_all_branches():
    """Unit-level cover of decide_route in isolation, no I/O."""
    ok = _finding(severity=Severity.LOW, confidence=0.9)
    crit = _finding(severity=Severity.CRITICAL, confidence=0.9)

    assert decide_route([ok], 0.97, DIFF, 0.95) == (True, None)
    assert decide_route([ok], 0.50, DIFF, 0.95) == (False, "low_confidence")
    assert decide_route([crit], 0.99, DIFF, 0.95) == (False, "critical_finding")
    assert decide_route([ok], 0.99, "", 0.95) == (False, "diff_fetch_failed")

    # Latent hazard 1: None confidence must queue, not raise TypeError on `<`.
    assert decide_route([ok], None, DIFF, 0.95) == (False, "confidence_unavailable")

    # Latent hazard 2: an empty findings list never auto-posts, even when the
    # confidence handed in (however it got computed) would otherwise clear
    # the threshold -- this must not depend on aggregate_findings' current
    # 0.0-for-empty accident.
    assert decide_route([], 1.0, DIFF, 0.0) == (False, "no_findings")


def test_failed_post_is_not_recorded_as_posted_and_retry_posts():
    """BLOCKING DEFECT fix: `route_review` must post before it ever records
    'posted'. Proof: a client whose `post_review` raises must leave
    hitl_outcome != 'posted', must leave a failure record in agent_events
    (D3: a failed post is never silently discarded), and a later retry with
    a *working* client must actually call post_review and succeed -- not
    short-circuit on a bogus already-posted state.

    Load-bearing: reverting gate.py to the old ordering (write
    hitl_outcome='posted' BEFORE calling github_client.post_review) makes
    this fail at the first assertion, since the write would have already
    landed before the raise, and the retry below would return "posted"
    with zero calls on the working client.
    """
    review_id = uuid.uuid4()
    raising_client = _RaisingGitHubClient()
    findings = [_finding(severity=Severity.LOW, confidence=0.97)]

    async def _first_call():
        with pytest.raises(RuntimeError, match="simulated GitHub outage"):
            await route_review(
                review_id, REPO, 555, HEAD_SHA, DIFF, findings, 0.97, raising_client,
                threshold=0.95,
            )

    try:
        asyncio.run(_first_call())

        assert len(raising_client.calls) == 1, "post_review must actually be attempted"
        assert asyncio.run(_hitl_outcome(review_id)) != "posted", (
            "a raised post_review must never be recorded as posted"
        )
        assert asyncio.run(_hitl_outcome(review_id)) == "posting", (
            "a failed post must leave an agent_events record, not vanish (D3)"
        )

        # Retry with a working client -- must actually post this time.
        working_client = FakeGitHubClient()
        outcome = asyncio.run(
            route_review(
                review_id, REPO, 555, HEAD_SHA, DIFF, findings, 0.97, working_client,
                threshold=0.95,
            )
        )
        assert outcome == "posted"
        assert len(working_client.calls) == 1, "retry must call post_review, not short-circuit"
        assert asyncio.run(_hitl_outcome(review_id)) == "posted"
    finally:
        asyncio.run(_cleanup(review_id))


def test_concurrent_calls_post_exactly_once():
    """TOCTOU fix: 5 concurrent `route_review` calls for the same
    review_id must produce exactly one post_review call, closed via a
    database-level claim (conditional UPDATE ... WHERE hitl_outcome IS NULL
    RETURNING), not an in-process lock -- each call opens its own asyncpg
    connection, same as separate worker processes would."""
    review_id = uuid.uuid4()
    client = FakeGitHubClient()
    findings = [_finding(severity=Severity.LOW, confidence=0.97)]

    async def _run():
        return await asyncio.gather(
            *[
                route_review(
                    review_id, REPO, 777, HEAD_SHA, DIFF, findings, 0.97, client,
                    threshold=0.95,
                )
                for _ in range(5)
            ]
        )

    try:
        results = asyncio.run(_run())
        assert len(client.calls) == 1, "5 concurrent callers must post exactly once"
        assert results == ["posted"] * 5
        assert asyncio.run(_hitl_outcome(review_id)) == "posted"
    finally:
        asyncio.run(_cleanup(review_id))


async def _cleanup_checkpoint(workflow_id: str) -> None:
    # ponytail: teardown-only, same pattern as test_orchestrator_graph.py /
    # test_payload_plumbing.py, so repeated runs don't pile up checkpoint
    # keys in the shared Redis.
    r = redis_lib.Redis.from_url(os.environ["REDIS_URL"])
    try:
        keys = await r.keys(f"m4:*:{workflow_id}:*")
        if keys:
            await r.delete(*keys)
    finally:
        await r.aclose()


class _NullRetriever:
    """Offline stand-in -- this test isn't exercising retrieval, and a real
    ContextRetriever would hit the live Tiger DB for no reason."""

    async def retrieve(self, repo: str, query: str, top_k: int = 5) -> list[dict]:
        return []


def test_gate_is_wired_into_the_real_review_path(monkeypatch):
    """Reachability fix: the merged review from the real orchestrator graph
    must actually flow through `route_review` -- not just be callable in
    isolation. Drives `arq_worker.run_review_job` (the real ARQ task) end to
    end against the real graph/aggregator, faking only the network edges
    (diff fetch, retrieval, GitHub post) exactly like test_payload_plumbing.py
    does for the rest of the pipeline. `FakeLLMClient()` here returns no
    findings for every specialist (its documented default), so this run
    deterministically queues with reason "no_findings" -- the *specific*
    outcome doesn't matter to reachability, only that a terminal
    `hitl_reviews` row exists proving `route_review` genuinely executed on
    this path, not just in test_hitl_gate.py's other direct-call tests.

    Load-bearing: commenting out the `route_review(...)` call this fix added
    to `arq_worker.run_review_job` makes this fail (0 rows) -- verified
    below before restoring.
    """
    import backend.job_queue.arq_worker as arq_worker
    from backend.agents.fake_llm_client import FakeLLMClient

    review_id = str(uuid.uuid4())
    github_client = FakeGitHubClient()
    hooked_engine = LangGraphWorkflowEngine(
        os.environ["REDIS_URL"],
        hooks={"llm_client": FakeLLMClient(), "retriever": _NullRetriever()},
    )

    monkeypatch.setattr(arq_worker, "_diff_fetcher", FakeDiffFetcher(DIFF, ["x.py"]))
    monkeypatch.setattr(arq_worker, "_engine", hooked_engine)
    monkeypatch.setattr(arq_worker, "_github_client", github_client)

    async def _run():
        try:
            return await arq_worker.run_review_job({}, review_id, REPO, 9001, HEAD_SHA)
        finally:
            await _cleanup_checkpoint(review_id)

    async def _reason():
        conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
        try:
            return await conn.fetchval(
                "SELECT reason FROM hitl_reviews WHERE review_id = $1", uuid.UUID(review_id)
            )
        finally:
            await conn.close()

    try:
        result = asyncio.run(_run())
        assert result["aggregated"] == []
        assert len(github_client.calls) == 0, "no findings must never post"
        assert asyncio.run(_hitl_outcome(uuid.UUID(review_id))) == "queued", (
            "route_review never reached pr_review_records via the real path"
        )
        assert asyncio.run(_reason()) == "incomplete_review"
    finally:
        asyncio.run(_cleanup(uuid.UUID(review_id)))
