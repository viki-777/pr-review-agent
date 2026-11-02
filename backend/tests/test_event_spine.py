USES_LIVE_SPINE = True  # this suite is the one that must really write to agent_events

import asyncio
import hashlib
import hmac
import json
import os
import uuid

import asyncpg
from fastapi.testclient import TestClient

from backend.api.webhook import app
from backend.job_queue.store import run_id

SECRET = "test-fixture-secret"  # not the real .env secret

PAYLOAD = {
    "action": "opened",
    "pull_request": {"number": 1, "title": "Add feature", "html_url": "https://github.com/x/y/pull/1"},
    "repository": {"full_name": "x/y"},
}
BODY = json.dumps(PAYLOAD).encode()


def _sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def _send_webhook(monkeypatch) -> uuid.UUID:
    """Post one fresh, uniquely-identified webhook delivery and return the
    review_id the ingress path derived for it."""
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    delivery_id = f"delivery-{uuid.uuid4()}"
    sha=uuid.uuid4().hex+'a'*8
    body=json.dumps({**PAYLOAD,"pull_request":{**PAYLOAD['pull_request'],"head":{"sha":sha}}}).encode()
    client = TestClient(app)
    resp = client.post(
        "/webhook",
        content=body,
        headers={"X-Hub-Signature-256": _sign(body), "X-GitHub-Delivery": delivery_id},
    )
    assert resp.status_code == 202
    return run_id('x/y',1,sha)


async def _cleanup(review_id: uuid.UUID) -> None:
    # ponytail: teardown-only DELETE so repeated test runs don't accumulate
    # rows — the append-only invariant is about application code (events.py
    # / router.py never UPDATE/DELETE agent_events), not test hygiene.
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
    try:
        await conn.execute("DELETE FROM agent_events WHERE review_id = $1", review_id)
        await conn.execute("DELETE FROM webhook_receipts WHERE review_id = $1", review_id)
        await conn.execute("DELETE FROM review_jobs WHERE id = $1", review_id)
    finally:
        await conn.close()


def test_valid_webhook_produces_span_start_end_pair(monkeypatch):
    review_id = _send_webhook(monkeypatch)

    async def _fetch():
        conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
        try:
            return await conn.fetch(
                "SELECT event_type, span_id, review_id FROM agent_events WHERE review_id = $1 ORDER BY ts",
                review_id,
            )
        finally:
            await conn.close()

    try:
        rows = asyncio.run(_fetch())
        assert len(rows) == 2
        assert rows[0]["event_type"] == "span.start"
        assert rows[1]["event_type"] == "span.end"
        assert rows[0]["span_id"] == rows[1]["span_id"]
        assert rows[0]["review_id"] == review_id == rows[1]["review_id"]
    finally:
        asyncio.run(_cleanup(review_id))


def test_trace_query_reconstructs_causal_order(monkeypatch):
    from backend.observability.events import get_trace

    review_id = _send_webhook(monkeypatch)
    try:
        trace = asyncio.run(get_trace(review_id))
        assert [row["event_type"] for row in trace] == ["span.start", "span.end"]
        assert trace[0]["ts"] <= trace[1]["ts"]
        assert all(row["review_id"] == review_id for row in trace)
    finally:
        asyncio.run(_cleanup(review_id))
