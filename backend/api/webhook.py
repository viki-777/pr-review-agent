import logging
import os

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import ValidationError
import json

from backend.webhook_receiver.parser import parse_event
from backend.webhook_receiver.router import route_event
from backend.webhook_receiver.validator import verify_signature

logger = logging.getLogger("webhook")
app = FastAPI()
from backend.api.operator import router as operator_router
app.include_router(operator_router)

@app.get("/health")
async def health():
    return {"status":"alive"}

@app.get("/ready")
async def ready():
    import asyncpg
    from redis.asyncio import Redis
    try:
        conn=await asyncpg.connect(os.environ["TIGER_DATABASE_URL"],timeout=3)
        try:
            await conn.fetchval("SELECT count(*) FROM review_jobs WHERE false")
        finally: await conn.close()
        redis=Redis.from_url(os.environ["REDIS_URL"],socket_timeout=3,socket_connect_timeout=3)
        try: await redis.ping()
        finally: await redis.aclose()
    except Exception:
        raise HTTPException(503,"dependencies unavailable") from None
    return {"status":"ready"}


@app.post("/webhook")
async def webhook(request: Request) -> Response:
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > 2_000_000:
            raise HTTPException(413, "webhook payload too large")
        chunks.append(chunk)
    body = b"".join(chunks)
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    signature = request.headers.get("x-hub-signature-256")
    delivery_id = request.headers.get("x-github-delivery")

    if not secret or not verify_signature(secret, body, signature):
        logger.warning("Webhook HMAC verification failed")
        raise HTTPException(status_code=401, detail="invalid signature")

    if not delivery_id:
        logger.warning("Webhook request missing x-github-delivery header")
        raise HTTPException(status_code=401, detail="missing delivery id")

    if request.headers.get("x-github-event", "pull_request") != "pull_request":
        return Response(status_code=202)
    try:
        event = parse_event(body)
    except (ValidationError, ValueError, json.JSONDecodeError):
        raise HTTPException(400, "invalid webhook payload") from None
    try:
        await route_event(delivery_id, event)
    except Exception:
        # No successful acknowledgement until PostgreSQL commits the inbox row.
        raise HTTPException(503, "review queue unavailable; retry delivery") from None
    return Response(status_code=202)
