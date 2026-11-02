import json

from backend.models.webhook import WebhookEvent


def parse_event(body: bytes) -> WebhookEvent:
    return WebhookEvent.model_validate(json.loads(body))
