"""LangGraph implementation of `core.workflow_engine.WorkflowEngine`
(ADR-001). This module and the rest of `backend/orchestrator/` are the only
code permitted to import langgraph directly."""
from __future__ import annotations

import uuid
from typing import Any
from contextlib import asynccontextmanager
import os

from backend.core.exceptions import WorkflowNotFoundError
from backend.core.workflow_engine import WorkflowEngine
from backend.observability.events import emit_agent_event
from backend.orchestrator.graph import build_graph
from backend.orchestrator.redis_checkpointer import AsyncRedisCheckpointer

@asynccontextmanager
async def production_engine():
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    async with AsyncPostgresSaver.from_conn_string(os.environ["TIGER_DATABASE_URL"]) as saver:
        yield LangGraphWorkflowEngine(checkpointer=saver, human_gate=True)

async def setup_checkpoints():
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    async with AsyncPostgresSaver.from_conn_string(os.environ["TIGER_DATABASE_URL"]) as saver:
        await saver.setup()


class LangGraphWorkflowEngine(WorkflowEngine):
    def __init__(self, redis_url: str | None = None, *, hooks: dict | None = None, checkpointer=None, human_gate=False):
        self._checkpointer = checkpointer if checkpointer is not None else AsyncRedisCheckpointer(redis_url)
        self._graph = build_graph(checkpointer=self._checkpointer, hooks=hooks, human_gate=human_gate)

    @staticmethod
    def _config(workflow_id: str) -> dict:
        return {"configurable": {"thread_id": workflow_id}}

    async def run(self, workflow_id: str, input: dict[str, Any]) -> dict[str, Any]:
        review_id = input.get("review_id", workflow_id)
        span_id = uuid.uuid4()
        # M3 carried debt: this span_id becomes every specialist's
        # parent_span below, so parent/child is finally non-NULL.
        try:
            await emit_agent_event(
                uuid.UUID(str(review_id)), "orchestrator", "span.start", span_id=span_id
            )
        except Exception:
            pass  # ponytail: telemetry best-effort, matches M3's ingress pattern

        state = {**input, "review_id": str(review_id), "parent_span": str(span_id)}
        result = await self._graph.ainvoke(state, self._config(workflow_id))

        try:
            await emit_agent_event(
                uuid.UUID(str(review_id)), "orchestrator", "span.end", span_id=span_id
            )
        except Exception:
            pass
        return result

    async def resume(self, workflow_id: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
        existing = await self._graph.aget_state(self._config(workflow_id))
        if not existing or not existing.values:
            raise WorkflowNotFoundError(f"no checkpoint for workflow {workflow_id!r}")
        return await self._graph.ainvoke(state, self._config(workflow_id))

    async def get_state(self, workflow_id: str) -> dict[str, Any] | None:
        snap = await self._graph.aget_state(self._config(workflow_id))
        return dict(snap.values) if snap and snap.values else None

    async def run_or_resume(self, workflow_id, input):
        snapshot = await self._graph.aget_state(self._config(workflow_id))
        if snapshot and snapshot.values:
            state = dict(snapshot.values)
            if snapshot.next and snapshot.next != ("human_approval",):
                return await self.resume(workflow_id)
            if any(state.get(f"{name}_result", {}).get("retryable") for name in ("security","quality","tests","docs")):
                return await self._graph.ainvoke(state, self._config(workflow_id))
            return state
        return await self.run(workflow_id,input)

    async def human_decision(self, workflow_id, action):
        from langgraph.types import Command
        snapshot=await self._graph.aget_state(self._config(workflow_id))
        if snapshot and snapshot.next == ("human_approval",):
            return await self._graph.ainvoke(Command(resume=action),self._config(workflow_id))
        return dict(snapshot.values) if snapshot else None
