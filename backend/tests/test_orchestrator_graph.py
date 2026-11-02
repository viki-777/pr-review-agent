import asyncio
import os
import uuid

import pytest
import redis.asyncio as redis_lib

import backend.agents.base_agent as base_agent_module
import backend.orchestrator.langgraph_engine as engine_module
from backend.orchestrator import nodes as nodes_module
from backend.orchestrator.langgraph_engine import LangGraphWorkflowEngine

SPECIALISTS = ("security", "quality", "tests", "docs")


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch):
    """This suite exercises the real graph/checkpointer against live Redis,
    but must never touch the live agent_events spine — follow M1/M3's
    pattern of stubbing emit_agent_event in every module that imported it.
    """

    async def _noop(*args, **kwargs):
        return uuid.uuid4()

    monkeypatch.setattr(nodes_module, "emit_agent_event", _noop)
    monkeypatch.setattr(engine_module, "emit_agent_event", _noop)
    # M5: specialist telemetry now lives in agents/base_agent.py, not nodes.py.
    monkeypatch.setattr(base_agent_module, "emit_agent_event", _noop)


async def _cleanup(workflow_id: str) -> None:
    # ponytail: teardown-only cleanup so repeated runs don't accumulate
    # checkpoint keys in the shared Upstash instance.
    r = redis_lib.Redis.from_url(os.environ["REDIS_URL"])
    try:
        keys = await r.keys(f"m4:*:{workflow_id}:*")
        if keys:
            await r.delete(*keys)
    finally:
        await r.aclose()


def test_fan_out_runs_concurrently_then_aggregates():
    """Proof of concurrency: every specialist node blocks on a 4-party
    barrier before returning. If the fan-out ran sequentially, the second
    node to reach `barrier.wait()` would block forever waiting for the
    other three, which never get a turn — this run would hang and
    `asyncio.wait_for` would raise TimeoutError. Completing within the
    timeout is only possible if all 4 nodes were genuinely in flight at
    once. The aggregator only sees the merged state after that join, which
    the graph's edges (all 4 specialists -> aggregate) enforce natively.
    """
    workflow_id = f"test-concurrency-{uuid.uuid4()}"
    hooks = {"barrier": asyncio.Barrier(len(SPECIALISTS))}
    engine = LangGraphWorkflowEngine(os.environ["REDIS_URL"], hooks=hooks)

    async def _run():
        return await asyncio.wait_for(
            engine.run(workflow_id, {"review_id": str(uuid.uuid4())}), timeout=10
        )

    try:
        result = asyncio.run(_run())
    finally:
        asyncio.run(_cleanup(workflow_id))

    for name in SPECIALISTS:
        assert result[name] == []
    assert result["aggregated"] == []


def test_resume_after_crash_skips_completed_node():
    """`docs` is rigged to raise once, simulating a worker crash after
    `security`/`quality`/`tests` have already completed and checkpointed
    their writes within the same fanned-out superstep. Resuming via
    `resume()` must not re-run the three that already finished — proven by
    a per-node call counter, not just by the final result shape.
    """
    workflow_id = f"test-resume-{uuid.uuid4()}"
    hooks = {"fail_once": {"docs": True}, "calls": {}}
    engine = LangGraphWorkflowEngine(os.environ["REDIS_URL"], hooks=hooks)
    review_id = str(uuid.uuid4())

    async def _crash_then_resume():
        # Single event loop for both phases: the checkpointer's Redis
        # connection is bound to the loop it was created on.
        with pytest.raises(RuntimeError, match="simulated crash in docs"):
            await engine.run(workflow_id, {"review_id": review_id})
        assert hooks["calls"] == {"security": 1, "quality": 1, "tests": 1, "docs": 1}

        result = await engine.resume(workflow_id)

        # security/quality/tests: still exactly 1 call each -> not re-run.
        # docs: 2 calls -> the crashed attempt, then the resumed retry.
        assert hooks["calls"] == {"security": 1, "quality": 1, "tests": 1, "docs": 2}
        return result

    try:
        result = asyncio.run(_crash_then_resume())
        assert result["aggregated"] == []
    finally:
        asyncio.run(_cleanup(workflow_id))
