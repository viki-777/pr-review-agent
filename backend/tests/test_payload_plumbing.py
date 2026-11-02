"""Payload-plumbing gate.

An L4 verifier traced the real production path and found the job payload
was empty end to end: `webhook_receiver/router.py`'s `enqueue_review_job`
received the full `WebhookEvent` (with `repository.full_name` and the PR
number on it) but its `_enqueue()` closure discarded `event` entirely and
pushed only a bare review_id string across the Redis queue; the worker then
built graph state as `{"review_id": review_id}` with no `repo`/`diff`/
`file_paths` at all. Every milestone's own tests passed because they
construct graph state directly and never exercise this path — four
specialists fanned out over an empty diff and grounding could never fire
(`retrieve_context` short-circuits whenever `repo is None`).

This test proves the real path -- webhook POST -> `route_event` ->
`enqueue_review_job` -> `enqueue_review` (Redis) -> `run_review_job`
(DiffFetcher) -> `LangGraphWorkflowEngine.run` -> a specialist node -- now
carries `repo` and `diff` all the way through. It fakes only the two actual
network edges that would otherwise make this an integration test against
infra it doesn't need to touch (the Redis *enqueue* call, and the GitHub
diff fetch); everything in between is the real code. Redis itself is still
used for real, for the graph's own checkpointing, exactly as
test_orchestrator_graph.py already does.

Verified to actually fail when the plumbing is removed: reverting
router.py's `_enqueue()` to call `enqueue_review(review_id_str)` (dropping
repo/pr_number) breaks the `job_args` unpack below with a ValueError, and
reverting arq_worker.py's `run_review_job` to skip the diff fetch leaves
`DIFF_TEXT` out of the specialist's LLM prompt and `REPO_FULL_NAME` out of
the retriever's `repo_seen` -- both checked by this test's final asserts.
"""
from __future__ import annotations

import asyncio
import os
import asyncpg
import uuid

import redis.asyncio as redis_lib

import backend.job_queue.arq_worker as arq_worker
from backend.job_queue.diff_fetcher import FakeDiffFetcher
from backend.models.webhook import Head, PullRequest, Repository, WebhookEvent
from backend.orchestrator.langgraph_engine import LangGraphWorkflowEngine
from backend.webhook_receiver.router import route_event
from backend.job_queue.store import dispatch_pending

REPO_FULL_NAME = "octocat/hello-world"
PR_NUMBER = 42
DIFF_TEXT = "diff --git a/backend/foo.py b/backend/foo.py\n+print('hello')\n"
FILE_PATHS = ["backend/foo.py"]

EVENT = WebhookEvent(
    action="opened",
    pull_request=PullRequest(head=Head(sha="b"*40),number=PR_NUMBER, title="t", html_url="https://x/y/pull/42"),
    repository=Repository(full_name=REPO_FULL_NAME),
)


class _RecordingLLMClient:
    """Captures the prompt a specialist actually sent its "LLM" call with —
    proves diff content reached the specialist, not just graph state."""

    def __init__(self):
        self.last_prompt: str | None = None

    async def complete(self, *, agent_type: str, prompt: str) -> list[dict]:
        self.last_prompt = prompt
        return []


class _RecordingRetriever:
    """Captures the repo it's asked to ground against. Returns no chunks so
    `retrieve_context` falls back to diff-only content -- grounding quality
    itself is test_context_retriever.py's job; this only proves `repo`
    reached the retrieval seam at all."""

    def __init__(self):
        self.repo_seen: str | None = None

    async def retrieve(self, repo: str, query: str, top_k: int = 5) -> list[dict]:
        self.repo_seen = repo
        return []


class _FakePool:
    """Stands in for the real arq/Redis pool `enqueue_review` opens — this
    test isn't proving the Redis client library works, it's proving what
    arguments `enqueue_review_job` hands it."""

    def __init__(self, sink: list) -> None:
        self._sink = sink

    async def enqueue_job(self, name: str, *args, **kwargs) -> None:
        self._sink.append((name, args))

    async def aclose(self) -> None:
        pass


async def _cleanup_checkpoint(workflow_id: str) -> None:
    # ponytail: teardown-only cleanup, same pattern as test_orchestrator_graph.py,
    # so repeated runs don't accumulate checkpoint keys in the shared Redis.
    r = redis_lib.Redis.from_url(os.environ["REDIS_URL"])
    try:
        keys = await r.keys(f"m4:*:{workflow_id}:*")
        if keys:
            await r.delete(*keys)
    finally:
        await r.aclose()


async def _cleanup_review_rows(review_id: str) -> None:
    """Since M7 wired `route_review` into `run_review_job`, this test's real-path
    run also writes `pr_review_records` (and possibly `hitl_reviews`). Those rows
    outlived the test and, because the M9 dashboard shows whichever review has the
    newest `created_at`, one leaked row per suite run shadowed the dashboard's own
    fixture and broke its demo gate. Scoped to this run's review_id only.
    """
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


def test_repo_and_diff_survive_webhook_to_specialist(monkeypatch):
    enqueued: list[tuple[str, tuple]] = []

    async def _fake_create_pool(*_a, **_kw):
        return _FakePool(enqueued)

    monkeypatch.setattr(arq_worker, "create_pool", _fake_create_pool)
    monkeypatch.setattr(arq_worker, "_diff_fetcher", FakeDiffFetcher(DIFF_TEXT, FILE_PATHS))

    llm = _RecordingLLMClient()
    retriever = _RecordingRetriever()
    hooked_engine = LangGraphWorkflowEngine(
        os.environ["REDIS_URL"], hooks={"llm_client": llm, "retriever": retriever}
    )
    monkeypatch.setattr(arq_worker, "_engine", hooked_engine)

    async def _run():
        delivery_id = f"delivery-{uuid.uuid4()}"
        await route_event(delivery_id, EVENT)

        # router.enqueue_review_job fires the Redis enqueue as a
        # fire-and-forget background task (`_enqueue`) -- wait for whatever
        # is still pending so the capture below is populated.
        await dispatch_pending({})

        assert len(enqueued) == 1, "webhook did not enqueue exactly one job"
        job_name, job_args = enqueued[0]
        assert job_name == "run_review_job"

        # Fails here (ValueError: not enough values to unpack) if router.py
        # regresses to enqueuing a bare review_id string again.
        review_id_str, repo, pr_number, head_sha = job_args
        assert repo == REPO_FULL_NAME
        assert pr_number == PR_NUMBER

        try:
            return await arq_worker.run_review_job({}, review_id_str, repo, pr_number, head_sha)
        finally:
            await _cleanup_checkpoint(review_id_str)
            await _cleanup_review_rows(review_id_str)

    result = asyncio.run(_run())

    # The graph ran (aggregator produced its usual empty-findings shape from
    # the scripted-empty FakeLLMClient stand-in above).
    assert result["aggregated"] == []

    # The load-bearing assertions: repo and diff actually reached a
    # specialist, not just graph state.
    assert retriever.repo_seen == REPO_FULL_NAME
    assert llm.last_prompt is not None
    assert DIFF_TEXT in llm.last_prompt
