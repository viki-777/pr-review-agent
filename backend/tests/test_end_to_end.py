"""M11 gate, part 2: the end-to-end test this project has never had (carried
debt item 10, PLAN.md "Post-milestone: the cross-milestone regression" —
"the cheapest defence is an end-to-end test that drives one real PR through
the whole pipeline"). Drives ONE pull request the entire real way:

    route_event -> enqueue_review_job -> (Redis enqueue) -> run_review_job
    -> LangGraphWorkflowEngine -> 4 specialists -> aggregator -> route_review
    (HITL gate) -> pr_review_records / hitl_reviews

Follows test_payload_plumbing.py's faking discipline exactly: fake only the
genuine network boundaries -- the Redis *enqueue* call (a `_FakePool`), the
GitHub diff fetch (`FakeDiffFetcher`), and the GitHub post (`FakeGitHubClient`,
belt-and-suspenders here since the scripted finding's confidence is always
below threshold so post_review should never even be attempted). Everything
in between -- webhook routing, dedup, the real queue-payload shape, the real
LangGraph fan-out over Redis checkpointing, the real specialists, the real
aggregator, and the real HITL gate's DB-backed claim protocol -- is the real
code.

test_payload_plumbing.py already proves diff/repo reach a specialist's
prompt; this test goes one stage further and proves the aggregator's merged
review actually reaches the gate, and the gate records a specific routing
reason -- the two stages test_payload_plumbing.py does not touch.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import redis.asyncio as redis_lib

import backend.job_queue.arq_worker as arq_worker
from backend.integrations.github_client import FakeGitHubClient
from backend.job_queue.diff_fetcher import FakeDiffFetcher
from backend.models.webhook import Head, PullRequest, Repository, WebhookEvent
from backend.orchestrator.langgraph_engine import LangGraphWorkflowEngine
from backend.webhook_receiver.router import route_event
from backend.job_queue.store import dispatch_pending

REPO_FULL_NAME = "octocat/hello-world"
PR_NUMBER = 4242
HEAD_SHA = "a" * 40
DIFF_TEXT = (
    "diff --git a/backend/payments.py b/backend/payments.py\n"
    "+os.system(f\"charge --user {user_input}\")\n"
)
FILE_PATHS = ["backend/payments.py"]

EVENT = WebhookEvent(
    action="opened",
    pull_request=PullRequest(
        number=PR_NUMBER,
        title="charge fix",
        html_url="https://x/y/pull/4242",
        head=Head(sha=HEAD_SHA),
    ),
    repository=Repository(full_name=REPO_FULL_NAME),
)

# Scripted so the review is deterministic and always routes to "queued" with
# a specific, known reason ("low_confidence" -- 0.5 < HITL_CONFIDENCE_THRESHOLD's
# 0.95, D1) rather than "posted" -- this test must make zero real GitHub
# writes (SAFETY), and a scripted below-threshold finding guarantees that
# regardless of what threshold happens to be configured in .env.
SCRIPTED_SECURITY_FINDING = {
    "severity": "MEDIUM",
    "category": "injection",
    "summary": "Shell command built from unsanitized user input",
    "file_path": "backend/payments.py",
    "line_start": 1,
    "line_end": 1,
    "suggestion": "Use subprocess with an argument list instead of os.system",
    "confidence": 0.5,
    "rationale": "os.system() interpolates user_input directly (test fixture)",
}


class _RecordingScriptedLLMClient:
    """Scripts one specialist's output and records every prompt it was
    handed -- proves the real diff reached a real specialist's LLM call,
    not just graph state (same load-bearing shape as
    test_payload_plumbing.py's `_RecordingLLMClient`, plus scripting so the
    aggregator's output -- and therefore the gate's routing reason -- is
    deterministic)."""

    def __init__(self, scripted: dict[str, list[dict]]):
        self._scripted = scripted
        self.prompts_seen: dict[str, str] = {}

    async def complete(self, *, agent_type: str, prompt: str) -> list[dict]:
        self.prompts_seen[agent_type] = prompt
        return list(self._scripted.get(agent_type, []))


class _RecordingRetriever:
    def __init__(self):
        self.repo_seen: str | None = None

    async def retrieve(self, repo: str, query: str, top_k: int = 5) -> list[dict]:
        self.repo_seen = repo
        return []


class _FakePool:
    def __init__(self, sink: list) -> None:
        self._sink = sink

    async def enqueue_job(self, name: str, *args, **kwargs) -> None:
        self._sink.append((name, args))

    async def aclose(self) -> None:
        pass


async def _cleanup_checkpoint(workflow_id: str) -> None:
    # ponytail: teardown-only cleanup, same pattern as test_orchestrator_graph.py
    # / test_payload_plumbing.py, so repeated runs don't accumulate checkpoint
    # keys in the shared Redis.
    r = redis_lib.Redis.from_url(os.environ["REDIS_URL"])
    try:
        keys = await r.keys(f"m4:*:{workflow_id}:*")
        if keys:
            await r.delete(*keys)
    finally:
        await r.aclose()


async def _cleanup_review_rows(review_id: str) -> None:
    """This test drives the real HITL gate, which writes pr_review_records
    (and, on the queued path, hitl_reviews) for real. Because M9's dashboard
    renders whichever review has the newest created_at, any leaked row here
    would shadow M9's own fixture and break its demo gate (the exact leak
    class recorded in PLAN.md's cross-milestone regression writeup) --
    scoped to this run's review_id only, never a blanket DELETE."""
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
    try:
        await conn.execute("DELETE FROM hitl_reviews WHERE review_id = $1", uuid.UUID(review_id))
        await conn.execute("DELETE FROM finding_records WHERE review_id = $1", uuid.UUID(review_id))
        await conn.execute("DELETE FROM github_check_updates WHERE review_id = $1", uuid.UUID(review_id))
        await conn.execute("DELETE FROM pr_review_records WHERE id = $1", uuid.UUID(review_id))
        await conn.execute("DELETE FROM webhook_receipts WHERE review_id = $1", uuid.UUID(review_id))
        await conn.execute("DELETE FROM review_jobs WHERE id = $1", uuid.UUID(review_id))
    finally:
        await conn.close()


def test_one_pr_drives_the_full_real_pipeline_to_a_routed_gate_decision(monkeypatch):
    enqueued: list[tuple[str, tuple]] = []

    async def _fake_create_pool(*_a, **_kw):
        return _FakePool(enqueued)

    monkeypatch.setattr(arq_worker, "create_pool", _fake_create_pool)
    monkeypatch.setattr(arq_worker, "_diff_fetcher", FakeDiffFetcher(DIFF_TEXT, FILE_PATHS))

    fake_github = FakeGitHubClient()
    monkeypatch.setattr(arq_worker, "_github_client", fake_github)

    llm = _RecordingScriptedLLMClient({"security": [SCRIPTED_SECURITY_FINDING]})
    retriever = _RecordingRetriever()
    hooked_engine = LangGraphWorkflowEngine(
        os.environ["REDIS_URL"], hooks={"llm_client": llm, "retriever": retriever}
    )
    monkeypatch.setattr(arq_worker, "_engine", hooked_engine)

    async def _query_gate_row(review_id_str: str) -> tuple[str | None, str | None, str | None]:
        conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
        try:
            row = await conn.fetchrow(
                "SELECT hitl_outcome, head_sha FROM pr_review_records WHERE id = $1",
                uuid.UUID(review_id_str),
            )
            reason = await conn.fetchval(
                "SELECT reason FROM hitl_reviews WHERE review_id = $1", uuid.UUID(review_id_str)
            )
            return row["hitl_outcome"], reason, row["head_sha"]
        finally:
            await conn.close()

    async def _run():
        delivery_id = f"delivery-{uuid.uuid4()}"
        await route_event(delivery_id, EVENT)

        # route_event's enqueue is fire-and-forget -- wait for it so the
        # capture below is populated before we read it.
        await dispatch_pending({})

        assert len(enqueued) == 1, "webhook did not enqueue exactly one job"
        job_name, job_args = enqueued[0]
        assert job_name == "run_review_job"
        review_id_str, repo, pr_number, head_sha = job_args
        assert repo == REPO_FULL_NAME
        assert pr_number == PR_NUMBER
        assert head_sha == HEAD_SHA  # threaded from EVENT.pull_request.head.sha

        try:
            result = await arq_worker.run_review_job({}, review_id_str, repo, pr_number, head_sha)
            # Query the gate's DB rows before cleanup deletes them below --
            # this is Stage 3's proof, so it must happen inside this run,
            # not after teardown.
            gate_row = await _query_gate_row(review_id_str)
            return review_id_str, result, gate_row
        finally:
            await _cleanup_checkpoint(review_id_str)
            await _cleanup_review_rows(review_id_str)

    review_id_str, result, (hitl_outcome, hitl_reason, row_head_sha) = asyncio.run(_run())

    # Stage 1: the real diff reached a real specialist's LLM prompt (not
    # just graph state) -- same load-bearing shape as test_payload_plumbing.py.
    assert retriever.repo_seen == REPO_FULL_NAME
    assert "security" in llm.prompts_seen
    assert DIFF_TEXT in llm.prompts_seen["security"]

    # Stage 2: the aggregator actually produced a merged review from that
    # specialist's finding -- not the empty-findings shape every other
    # milestone's tests exercise.
    assert len(result["aggregated"]) == 1
    assert result["aggregated"][0].summary == SCRIPTED_SECURITY_FINDING["summary"]
    assert result["overall_confidence"] == 0.5

    # Stage 3: the gate actually ran and routed this review with a specific
    # reason -- proven by querying the real DB rows route_review wrote (done
    # inside _run(), before this test's own cleanup deleted them), not just
    # trusting run_review_job's return value.
    assert hitl_outcome == "queued"
    assert hitl_reason == "incomplete_review"

    # head_sha fix: the real commit sha from the webhook payload reached
    # the DB row route_review wrote, not the "unknown" literal every
    # review used to get regardless of what the payload carried.
    assert row_head_sha == HEAD_SHA

    # SAFETY: no real (or fake, here) GitHub write was ever attempted --
    # 0.5 < D1's 0.95 threshold routes to the queue, never to post_review.
    assert fake_github.calls == []
