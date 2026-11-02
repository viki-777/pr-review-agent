"""Validate review eligibility; persist accepted work before acknowledging it."""
import uuid
from backend.job_queue.store import accept
from backend.models.webhook import WebhookEvent
from backend.observability.events import emit_agent_event
from backend.settings import get_settings

def review_id_for(delivery_id):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"urn:webhook-delivery:{delivery_id}")

async def enqueue_review_job(event, review_id=None):
    # Compatibility seam; production ingress uses the durable inbox directly.
    from backend.job_queue.arq_worker import enqueue_review
    from backend.job_queue.store import run_id
    pr, repo = event.pull_request, event.repository.full_name
    await enqueue_review(str(review_id or run_id(repo,pr.number,pr.head.sha)),repo,pr.number,pr.head.sha)

async def route_event(delivery_id: str, event: WebhookEvent) -> bool:
    pr = event.pull_request
    if event.action not in {"opened","reopened","synchronize","ready_for_review"}:
        return False
    if not pr or pr.draft or pr.state != "open" or not pr.head or not event.repository:
        return False
    allowed = get_settings().allowed_repos
    if allowed and event.repository.full_name.lower() not in {r.lower() for r in allowed}:
        return False
    return await accept(delivery_id,event)
