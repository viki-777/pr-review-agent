import hashlib
import hmac
import json
import pytest


from fastapi.testclient import TestClient

from backend.api.webhook import app
from backend.webhook_receiver import router as router_module

SECRET = "test-fixture-secret"  # not the real .env secret

PAYLOAD = {
    "action": "opened",
    "pull_request": {"number": 1, "head":{"sha":"a"*40}, "title": "Add feature", "html_url": "https://github.com/x/y/pull/1"},
    "repository": {"full_name": "x/y"},
}
BODY = json.dumps(PAYLOAD).encode()


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch):
    """These are unit tests for HMAC/dedup — they must never touch the live DB.

    Without this, a run with TIGER_DATABASE_URL in the environment appends rows
    to agent_events under fixed delivery ids, accumulating forever (the spine is
    append-only, so nothing ever cleans them up). M3's own suite covers the real
    emit path against the database.
    """

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(router_module, "emit_agent_event", _noop)
    seen=set()
    async def accept(delivery_id,event):
        fresh=delivery_id not in seen
        seen.add(delivery_id)
        return fresh
    monkeypatch.setattr(router_module,"accept",accept)


def test_valid_signature_new_delivery_returns_202(monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    client = TestClient(app)
    resp = client.post(
        "/webhook",
        content=BODY,
        headers={
            "X-Hub-Signature-256": _sign(BODY),
            "X-GitHub-Delivery": "delivery-valid",
        },
    )
    assert resp.status_code == 202


def test_tampered_or_missing_signature_returns_401(monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    client = TestClient(app)

    tampered = client.post(
        "/webhook",
        content=BODY,
        headers={
            "X-Hub-Signature-256": "sha256=" + "0" * 64,
            "X-GitHub-Delivery": "delivery-tampered",
        },
    )
    assert tampered.status_code == 401

    unsigned = client.post(
        "/webhook",
        content=BODY,
        headers={"X-GitHub-Delivery": "delivery-unsigned"},
    )
    assert unsigned.status_code == 401


def test_replayed_delivery_id_dropped_no_second_enqueue(monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
    accepted=set()
    async def accept(delivery_id,event):
        accepted.add(delivery_id)
        return True
    monkeypatch.setattr(router_module,"accept",accept)

    client = TestClient(app)
    headers = {
        "X-Hub-Signature-256": _sign(BODY),
        "X-GitHub-Delivery": "delivery-replay",
    }
    first = client.post("/webhook", content=BODY, headers=headers)
    second = client.post("/webhook", content=BODY, headers=headers)

    assert first.status_code == 202
    assert second.status_code == 202
    assert len(accepted) == 1
