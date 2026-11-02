"""The 4 real specialist nodes (security/quality/tests/docs) and the
aggregator that joins them (M5 — replaces M4's empty-list stubs). Each
specialist node wraps a `backend/agents/*_agent.py` BaseAgent subclass; the
node's own job is just graph plumbing (state in, dict out) plus the
test-only concurrency/resume hooks carried over from M4.
"""
from __future__ import annotations

import os
import uuid
from collections.abc import Awaitable, Callable

from backend.agents.base_agent import LLMClient
from backend.agents.docs_agent import DocsAgent
from backend.agents.fake_llm_client import FakeLLMClient
from backend.agents.openai_llm_client import OpenAILLMClient
from backend.agents.quality_agent import QualityAgent
from backend.agents.security_agent import SecurityAgent
from backend.agents.tests_agent import TestsAgent
from backend.agents.aggregator import aggregate_findings
from backend.memory.context_retriever import ContextRetriever
from backend.memory.embedder import EmbeddingClient, FakeEmbeddingClient
from backend.memory.tiger_client import TigerMemoryClient
from backend.observability.events import emit_agent_event
from backend.orchestrator.state import ReviewState

SPECIALISTS = ("security", "quality", "tests", "docs")

_AGENT_CLASSES = {
    "security": SecurityAgent,
    "quality": QualityAgent,
    "tests": TestsAgent,
    "docs": DocsAgent,
}


def _default_embedding_client() -> EmbeddingClient:
    from backend.memory.local_embedder import embedding_client
    return embedding_client()


def _default_llm_client() -> LLMClient:
    from backend.settings import get_settings
    from backend.agents.openai_llm_client import GROQ_BASE_URL
    settings = get_settings()
    if not settings.enable_real_llm or settings.llm_provider == "fake":
        return FakeLLMClient()
    return OpenAILLMClient(
        api_key=settings.groq_api_key.get_secret_value(), model=settings.groq_model,
        base_url=GROQ_BASE_URL, fallback_model=settings.groq_fallback_model,
        input_usd_per_1m=settings.input_price, output_usd_per_1m=settings.output_price,
    )


def make_specialist_node(
    name: str, hooks: dict | None = None
) -> Callable[[ReviewState], Awaitable[dict]]:
    """Build one specialist node.

    `hooks` is test-only instrumentation, unused in production:
      - hooks["barrier"]: an `asyncio.Barrier(len(SPECIALISTS))` every node
        blocks on before running its agent. Real concurrent execution lets
        all N nodes reach the barrier and proceed; sequential execution
        would deadlock on the first node's wait() — a hang the test can
        assert against, proving genuine concurrency.
      - hooks["fail_once"]: a dict of {name: True} — this node raises once
        (simulating a crashed worker) the first time it runs, then succeeds
        on the next (resumed) run.
      - hooks["calls"]: a dict this node increments on every invocation, so
        a test can prove an already-completed node is not re-run on resume.
      - hooks["llm_client"]: an `LLMClient` (e.g. a scripted `FakeLLMClient`)
        shared by all specialists this run. Defaults to
        `_default_llm_client()` — D2b: an empty `FakeLLMClient` unless
        `ENABLE_REAL_LLM` is explicitly truthy AND a key is present (M11).
      - hooks["retriever"]: a `ContextRetriever` shared by all specialists
        this run. Defaults to a real one (`TigerMemoryClient` +
        `_default_embedding_client()`) so grounding actually reaches
        `code_chunks` in production — M6 shipped this retriever with no
        caller; this default is that caller. `repo` (per-review, not
        per-node) comes from `state["repo"]` at call time instead of
        construction time; retrieval is a no-op whenever it's absent
        (`retrieve_context`'s existing diff-only fallback), which is every
        existing test and any review whose input didn't set it.
    """
    hooks = hooks or {}
    barrier = hooks.get("barrier")
    fail_once = hooks.get("fail_once")
    calls = hooks.get("calls")
    llm_client = hooks.get("llm_client") or _default_llm_client()
    embedder = _default_embedding_client()
    retriever = hooks.get("retriever") or ContextRetriever(
        TigerMemoryClient(model_id=getattr(embedder, "model_id", None)), embedder
    )
    agent = _AGENT_CLASSES[name](llm_client, retriever=retriever)

    async def _node(state: ReviewState) -> dict:
        if calls is not None:
            calls[name] = calls.get(name, 0) + 1

        if fail_once is not None and fail_once.get(name):
            fail_once[name] = False
            raise RuntimeError(f"simulated crash in {name}")

        if barrier is not None:
            await barrier.wait()

        review_id = uuid.UUID(str(state["review_id"]))
        parent_span = state.get("parent_span")
        parent_uuid = uuid.UUID(str(parent_span)) if parent_span else None

        from backend.agents.diff_batches import split_diff
        from backend.models.results import SpecialistResult
        try:
            batches=split_diff(state.get("diff",""))
        except ValueError:
            result=SpecialistResult(status="skipped",reason="diff_budget_exceeded")
            return {name:[],f"{name}_result":result.model_dump(mode="json")}
        results=[]
        for batch in batches:
            results.append(await agent.review_result(review_id,batch,state.get("file_paths",[]),
                parent_span=parent_uuid,repo=state.get("repo"),revision=state.get("index_revision")))
        failures=[r for r in results if r.status!="ok"]
        result=SpecialistResult(status=failures[0].status if failures else "ok",
            reason=failures[0].reason if failures else None,
            findings=[f for r in results for f in r.findings],latency_ms=sum(r.latency_ms for r in results),
            simulated=any(r.simulated for r in results),retryable=any(r.retryable for r in results),
            retry_after_seconds=max((r.retry_after_seconds for r in results),default=0))
        return {name: result.findings, f"{name}_result": result.model_dump(mode="json")}

    _node.__name__ = f"specialist_{name}"
    return _node


async def aggregate(state: ReviewState) -> dict:
    """Runs only after all 4 specialist branches join. Plain graph edges
    from each specialist into this node are enough — LangGraph's Pregel
    superstep model enforces the join natively; nothing here orchestrates
    it by hand."""
    review_id = uuid.UUID(str(state["review_id"]))
    parent_span = state.get("parent_span")
    parent_uuid = uuid.UUID(str(parent_span)) if parent_span else None
    span_id = uuid.uuid4()

    try:
        await emit_agent_event(
            review_id, "aggregator", "span.start", span_id=span_id, parent_span=parent_uuid
        )
    except Exception:
        pass

    all_findings = [
        *state.get("security", []),
        *state.get("quality", []),
        *state.get("tests", []),
        *state.get("docs", []),
    ]
    result = aggregate_findings(all_findings)
    from backend.agents.confidence import annotate_evidence
    annotate_evidence(result["findings"], state.get("diff", ""))
    calibration_error = False
    try:
        from backend.evaluation.calibration import apply_calibration
        apply_calibration(result["findings"])
    except (ValueError, KeyError, OSError):
        calibration_error = True

    try:
        await emit_agent_event(
            review_id,
            "aggregator",
            "span.end",
            span_id=span_id,
            parent_span=parent_uuid,
            outcome="ok",
            confidence=result["overall_confidence"],
        )
    except Exception:
        pass

    blockers = list(state.get("preflight_blockers", []))
    if calibration_error:
        blockers.append("calibration_profile_invalid")
    if any(not f.confidence_components.get("diff_location_verified") for f in result["findings"]):
        blockers.append("unverified_finding_location")
    for name in SPECIALISTS:
        status = state.get(f"{name}_result", {})
        if status.get("status") != "ok":
            blockers.append(f"{name}:{status.get('reason') or 'incomplete'}")
        if status.get("simulated"):
            blockers.append(f"{name}:simulated")
    return {"aggregated": result["findings"], "overall_confidence": result["overall_confidence"], "review_blockers": blockers}
