"""ADR-001's swap seam: the abstract orchestration engine interface.

All code outside backend/orchestrator/ must reach orchestration through this
interface, never LangGraph directly (invariant `workflow-engine-boundary` in
.genesis/context-graph.json). If scale ever demands Temporal (design doc
ADR-001, "Phase 13+"), a TemporalWorkflowEngine implements this same
interface and swaps in — nothing else in the codebase changes.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class WorkflowEngine(ABC):
    @abstractmethod
    async def run(self, workflow_id: str, input: dict[str, Any]) -> dict[str, Any]:
        """Start a new workflow run and return its final state."""

    @abstractmethod
    async def resume(self, workflow_id: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
        """Resume a workflow from its last checkpoint (optionally merging
        `state` into the resumed input), continuing without re-running
        already-completed nodes."""

    @abstractmethod
    async def get_state(self, workflow_id: str) -> dict[str, Any] | None:
        """Return the current checkpointed state, or None if none exists."""
