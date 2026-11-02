"""The event spine: one append-only table (agent_events) for every span, LLM
call, tool call, decision, and escalation. Never UPDATE or DELETE here — the
spine is append-only by construction (audit trail + trace viewer + cost
ledger all read this one stream, per design doc section 2.3 / 3.9).

ponytail: connection-per-call, no pool. Fine at webhook-ingress volume;
switch to asyncpg.create_pool() when concurrent LLM/tool spans (M4+) make
per-call connect overhead matter.
"""
import json
import os
from datetime import datetime, timezone
from uuid import UUID, uuid4

import asyncpg

_INSERT_SQL = """
INSERT INTO agent_events (
    ts, review_id, agent, span_id, parent_span, event_type,
    model, tokens_in, tokens_out, cost_usd, latency_ms,
    outcome, confidence, payload
) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14::jsonb)
"""

_TRACE_SQL = "SELECT * FROM agent_events WHERE review_id = $1 ORDER BY ts"


def _dsn() -> str:
    return os.environ["TIGER_DATABASE_URL"]


async def emit_agent_event(
    review_id: UUID,
    agent: str,
    event_type: str,
    *,
    span_id: UUID | None = None,
    parent_span: UUID | None = None,
    model: str | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    cost_usd: float | None = None,
    latency_ms: int | None = None,
    outcome: str | None = None,
    confidence: float | None = None,
    payload: dict | None = None,
) -> UUID:
    """Append one row to agent_events. Returns the span_id used (generated if
    not given, so a span.start/span.end pair can share one by passing the
    same span_id to both calls)."""
    span_id = span_id or uuid4()
    conn = await asyncpg.connect(_dsn())
    try:
        await conn.execute(
            _INSERT_SQL,
            datetime.now(timezone.utc), review_id, agent, span_id, parent_span, event_type,
            model, tokens_in, tokens_out, cost_usd, latency_ms, outcome, confidence,
            json.dumps(payload) if payload is not None else None,
        )
    finally:
        await conn.close()
    return span_id


async def get_trace(review_id: UUID) -> list[asyncpg.Record]:
    """Reconstruct one review's timeline in causal order."""
    conn = await asyncpg.connect(_dsn())
    try:
        return await conn.fetch(_TRACE_SQL, review_id)
    finally:
        await conn.close()
