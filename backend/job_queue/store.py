"""PostgreSQL inbox/outbox. Acceptance is durable before returning HTTP 202."""
import os
import uuid
import time
import asyncpg

POLICY_VERSION = "groq-local-v1"
def run_id(repo, pr_number, head_sha):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"pr-review:{repo.lower()}:{pr_number}:{head_sha}:{POLICY_VERSION}")

async def accept(delivery_id, event):
    started=time.monotonic()
    repo, pr = event.repository.full_name, event.pull_request
    review_id = run_id(repo, pr.number, pr.head.sha)
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"], timeout=10)
    try:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,3))",delivery_id)
            if await conn.fetchval("SELECT 1 FROM webhook_receipts WHERE delivery_id=$1",delivery_id):
                return False
            await conn.execute("""INSERT INTO review_jobs(id,repo,pr_number,head_sha,policy_version)
                VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING""",review_id,repo,pr.number,pr.head.sha,POLICY_VERSION)
            receipt = await conn.fetchval("""INSERT INTO webhook_receipts(delivery_id,review_id)
                VALUES($1,$2) ON CONFLICT DO NOTHING RETURNING delivery_id""",delivery_id,review_id)
            if receipt:
                span_id=uuid.uuid4()
                await conn.execute("""INSERT INTO agent_events(ts,review_id,agent,span_id,event_type,outcome,latency_ms)
                    VALUES(clock_timestamp(),$1,'ingress',$2,'span.start',NULL,NULL),
                          (clock_timestamp(),$1,'ingress',$2,'span.end','accepted',$3)""",review_id,span_id,int((time.monotonic()-started)*1000))
            return receipt is not None
    finally: await conn.close()

async def dispatch_check_updates(ctx):
    if os.getenv("GITHUB_CHECKS_ENABLED","false").lower()!='true': return
    from backend.integrations.github_client import GitHubReviewClient
    client=GitHubReviewClient()
    conn=await asyncpg.connect(os.environ['TIGER_DATABASE_URL'],timeout=10)
    try:
        async with conn.transaction():
            rows=await conn.fetch("""SELECT u.*,r.repo,r.head_sha FROM github_check_updates u
                JOIN pr_review_records r ON r.id=u.review_id WHERE u.status='pending'
                ORDER BY u.updated_at FOR UPDATE OF u SKIP LOCKED LIMIT 10""")
            for row in rows:
                try:
                    await client.check_run(row['repo'],row['head_sha'],str(row['review_id']),row['conclusion'],row['summary'])
                    await conn.execute("UPDATE github_check_updates SET status='posted',last_error=NULL WHERE review_id=$1",row['review_id'])
                except Exception as error:
                    await conn.execute("UPDATE github_check_updates SET last_error=$2 WHERE review_id=$1",row['review_id'],type(error).__name__)
    finally: await conn.close()

async def dispatch_pending(ctx):
    from backend.job_queue.arq_worker import enqueue_review
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"], timeout=10)
    try:
        # A lost Redis queue is recovered from this table. Stable ARQ job IDs deduplicate
        # overlapping dispatchers; the SQL worker lease handles expired Redis results.
        rows = await conn.fetch("""SELECT * FROM review_jobs WHERE
            status IN ('pending','retry','queued') AND available_at<=now()
            OR (status='running' AND lease_until<now()) ORDER BY created_at LIMIT 50""")
        for row in rows:
            await enqueue_review(str(row['id']),row['repo'],row['pr_number'],row['head_sha'])
            await conn.execute("""UPDATE review_jobs SET status='queued',available_at=now()+interval '1 minute'
                WHERE id=$1 AND status IN ('pending','retry','queued')""",row['id'])
    finally: await conn.close()
