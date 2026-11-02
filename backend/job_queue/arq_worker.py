"""Durable review jobs, bounded retries, dead letters and PostgreSQL checkpoints."""
import asyncio
import json
import os
import uuid
from typing import Any
import asyncpg
from arq import cron
from arq.connections import RedisSettings, create_pool
from backend.hitl.gate import route_review
from backend.integrations.github_client import GitHubReviewClient
from backend.job_queue.diff_fetcher import GitHubDiffFetcher, StaleReview
from backend.observability.events import emit_agent_event
from backend.orchestrator.langgraph_engine import LangGraphWorkflowEngine
from backend.job_queue.store import dispatch_pending,dispatch_check_updates

_engine = _diff_fetcher = _github_client = None

def _redis_settings():
    settings = RedisSettings.from_dsn(os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"))
    settings.conn_timeout = 8
    settings.conn_retries = 5
    return settings

def _get_engine(): return _engine
def _get_diff_fetcher(): return _diff_fetcher or GitHubDiffFetcher()
def _get_github_client(): return _github_client or GitHubReviewClient()

async def _execute(review_id,repo,pr_number,head_sha):
    fetcher = _get_diff_fetcher()
    preflight_blockers = []
    if isinstance(fetcher,GitHubDiffFetcher):
        diff, paths = await fetcher.fetch(repo,pr_number,head_sha)
        base_sha = getattr(fetcher,"base_sha",None)
        try:
            from backend.data.github_ingestion import ensure_github_snapshot
            await ensure_github_snapshot(repo,base_sha)
        except Exception as error:
            preflight_blockers.append(f"repository_index:{type(error).__name__}")
    else:
        diff, paths = await fetcher.fetch(repo,pr_number)
        base_sha = getattr(fetcher,"base_sha",None)
    initial = {"review_id":review_id,"repo":repo,"diff":diff,"file_paths":paths,
               "index_revision":base_sha or head_sha,"preflight_blockers":preflight_blockers}
    if _engine is not None:
        result = await _engine.run(review_id,initial)
    else:
        from backend.orchestrator.langgraph_engine import production_engine
        async with production_engine() as engine:
            result = await engine.run_or_resume(review_id,initial)
    return result, diff

async def run_review_job(ctx: dict, review_id: str, repo=None, pr_number=None, head_sha=None) -> dict[str,Any]:
    if not repo or not pr_number or not head_sha:
        raise ValueError("Review job requires repository, PR number and head SHA")
    identity = uuid.UUID(review_id)
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"],timeout=10)
    try:
        await conn.execute("""INSERT INTO review_jobs(id,repo,pr_number,head_sha)
            VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING""",identity,repo,pr_number,head_sha)
        attempt = await conn.fetchval("""UPDATE review_jobs SET status='running', attempts=attempts+1,
            lease_until=now()+interval '31 minutes',updated_at=now()
            WHERE id=$1 AND status NOT IN ('completed','dead','stale')
            AND (status!='running' OR lease_until<now()) RETURNING attempts""",identity)
        if attempt is None:
            return {"status":"already_claimed_or_completed"}
        retry_delay=0
        try:
            result,diff = await _execute(review_id,repo,pr_number,head_sha)
            retry_delay=max(result.get(f"{name}_result",{}).get("retry_after_seconds",0) for name in ("security","quality","tests","docs"))
            retryable = any(result.get(f"{name}_result",{}).get("retryable") for name in ("security","quality","tests","docs"))
            if retryable and attempt < 3:
                raise RuntimeError("retryable_specialist_failure")
            outcome = await route_review(identity,repo,pr_number,head_sha,diff,
                result.get("aggregated",[]),result.get("overall_confidence"),_get_github_client(),
                review_blockers=result.get("review_blockers",["execution_status_unavailable"]))
            serial = json.dumps(result,default=lambda v:v.model_dump(mode="json") if hasattr(v,"model_dump") else str(v))
            await conn.execute("UPDATE review_jobs SET status='completed',result=$2::jsonb,lease_until=NULL,updated_at=now() WHERE id=$1",identity,serial)
            return {"status":"completed","outcome":outcome,**result}
        except StaleReview:
            await conn.execute("UPDATE review_jobs SET status='stale',lease_until=NULL,updated_at=now() WHERE id=$1",identity)
            return {"status":"stale"}
        except Exception as error:
            status = "dead" if attempt >= 3 else "retry"
            await conn.execute("""UPDATE review_jobs SET status=$2,last_error=$3,lease_until=NULL,
                available_at=now()+($4*interval '1 second'),updated_at=now() WHERE id=$1""",
                identity,status,type(error).__name__,max(retry_delay,min(300,15*2**attempt)))
            # Durable failure state is authoritative even if telemetry is unavailable.
            return {"status":status,"error":type(error).__name__,"attempt":attempt}
    finally:
        await conn.close()

async def enqueue_review(review_id,repo=None,pr_number=None,head_sha=None):
    pool = await create_pool(_redis_settings())
    try:
        await pool.enqueue_job("run_review_job",review_id,repo,pr_number,head_sha,_job_id=f"review:{review_id}")
    finally: await pool.aclose()

async def on_startup(ctx):
    await dispatch_pending(ctx)

class WorkerSettings:
    functions = [run_review_job]
    cron_jobs = [cron(dispatch_pending,second={0,15,30,45},run_at_startup=True),cron(dispatch_check_updates,second={5,35})]
    on_startup = on_startup
    redis_settings = _redis_settings()
    max_jobs = 1
    job_timeout = 1800
    keep_result = 0
    max_tries = 3
