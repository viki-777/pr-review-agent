"""Default tests never use production credentials or service connections."""
import os
from unittest.mock import AsyncMock
import pytest

SERVICE_MODULES = {"test_context_retriever", "test_event_spine", "test_orchestrator_graph", "test_payload_plumbing", "test_end_to_end", "test_hitl_gate"}

def pytest_collection_modifyitems(config, items):
    for item in items:
        service = item.module.__name__.split(".")[-1] in SERVICE_MODULES or item.get_closest_marker("integration") is not None
        if item.name == "test_decide_route_pure_function_covers_all_branches":
            service = False
        item.add_marker(pytest.mark.integration if service else pytest.mark.unit)
        if service and not config.getoption("--integration"):
            item.add_marker(pytest.mark.skip(reason="requires --integration and disposable service URLs"))

@pytest.fixture(autouse=True)
def isolate_services(request, monkeypatch):
    for name in ("ENABLE_REAL_LLM", "ENABLE_REAL_EMBEDDINGS", "OPENAI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for key, value in {"EMBEDDING_PROVIDER":"fake", "DAILY_BUDGET_USD":"1", "HITL_CONFIDENCE_THRESHOLD":".95", "AUTO_POST_ENABLED":"false", "REDIS_URL":"redis://127.0.0.1:16379/15", "TIGER_DATABASE_URL":"postgresql://test:test@127.0.0.1:15432/test"}.items():
        monkeypatch.setenv(key, value)
    service = request.node.get_closest_marker("integration") is not None
    if service:
        for target, source in (("TIGER_DATABASE_URL", "TEST_DATABASE_URL"), ("REDIS_URL", "TEST_REDIS_URL")):
            value = os.environ.get(source)
            if not value:
                pytest.fail(f"{source} must explicitly identify a disposable service")
            monkeypatch.setenv(target, value)
    else:
        monkeypatch.setattr("asyncpg.connect", AsyncMock(side_effect=RuntimeError("Unit tests cannot access PostgreSQL")))
    from backend.agents import base_agent
    from backend.economics.budget import BudgetGuard
    monkeypatch.setattr(base_agent, "_budget_guard", BudgetGuard(daily_cap_usd=1, spend_reader=AsyncMock(return_value=0)))
    if not getattr(request.module, "USES_LIVE_SPINE", False):
        for path in ("backend.observability.events", "backend.webhook_receiver.router", "backend.agents.base_agent", "backend.orchestrator.nodes", "backend.orchestrator.langgraph_engine", "backend.job_queue.arq_worker", "backend.hitl.gate"):
            module = __import__(path, fromlist=["emit_agent_event"])
            if hasattr(module, "emit_agent_event"):
                monkeypatch.setattr(module, "emit_agent_event", AsyncMock())
