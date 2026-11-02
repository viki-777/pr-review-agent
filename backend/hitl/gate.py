"""Persist review decisions atomically; serialize posting and retain ambiguous-write intent."""
import json
import os
from uuid import UUID
import asyncpg
from backend.models.findings import Finding
from backend.models.enums import Severity
from backend.settings import get_settings
from backend.integrations.review_format import format_review
from backend.integrations.github_client import AmbiguousPost
from backend.observability.events import emit_agent_event

def decide_route(findings, overall_confidence, diff, threshold, review_blockers=None):
    findings=[f if isinstance(f,Finding) else Finding.model_validate(f) for f in (findings or [])]
    if not diff or not diff.strip(): return False,"diff_fetch_failed"
    if review_blockers: return False,"incomplete_review"
    if not findings: return False,"no_findings"
    if any(f.severity==Severity.CRITICAL for f in findings): return False,"critical_finding"
    if overall_confidence is None: return False,"confidence_unavailable"
    if overall_confidence<threshold: return False,"low_confidence"
    return True,None

def _format_review_body(findings):
    return format_review(findings,"","")[0]

async def _lock(conn,review_id):
    await conn.execute("SELECT pg_advisory_lock(hashtextextended($1,2))",str(review_id))

async def _publish(conn,record,findings,github_client):
    review_id=record["id"]
    marker=f"<!-- ai-pr-review:{review_id}:{record['head_sha']} -->"
    body,comments=format_review(findings,record["review_diff"] or "",marker)
    previous=record["post_attempted_at"] is not None
    await conn.execute("UPDATE pr_review_records SET post_attempted_at=COALESCE(post_attempted_at,now()),hitl_outcome='posting',updated_at=now() WHERE id=$1",review_id)
    try:
        posted=await github_client.post_review(record["repo"],record["pr_number"],body,
            commit_id=record["head_sha"],comments=comments,marker=marker,previous_attempt=previous)
    except AmbiguousPost:
        await conn.execute("UPDATE pr_review_records SET hitl_outcome='uncertain',status='needs_reconciliation',updated_at=now() WHERE id=$1",review_id)
        raise
    except Exception:
        # Retain posting intent; never retry an external write blindly.
        await conn.execute("UPDATE pr_review_records SET status='post_failed',updated_at=now() WHERE id=$1",review_id)
        raise
    await conn.execute("""UPDATE pr_review_records SET hitl_outcome='posted',status='completed',
        github_review_id=$2,updated_at=now() WHERE id=$1""",review_id,posted.get("id"))
    await _schedule_check(conn,review_id,"neutral","Review posted to GitHub.")
    return "posted"

async def _schedule_check(conn,review_id,conclusion,summary):
    await conn.execute("""INSERT INTO github_check_updates(review_id,conclusion,summary)
        VALUES($1,$2,$3) ON CONFLICT(review_id) DO UPDATE SET conclusion=$2,summary=$3,status='pending',updated_at=now()""",review_id,conclusion,summary)

async def route_review(review_id,repo,pr_number,head_sha,diff,findings,overall_confidence,github_client,threshold=None,review_blockers=None):
    findings=[f if isinstance(f,Finding) else Finding.model_validate(f) for f in (findings or [])]
    settings=get_settings()
    threshold=settings.confidence_threshold if threshold is None else threshold
    conn=await asyncpg.connect(os.environ["TIGER_DATABASE_URL"],timeout=10,command_timeout=30)
    try:
        await _lock(conn,review_id)
        existing=await conn.fetchrow("SELECT * FROM pr_review_records WHERE id=$1",review_id)
        if existing and existing["hitl_outcome"] in ("posted","queued","rejected"):
            return existing["hitl_outcome"]
        if existing and existing["post_attempted_at"]:
            saved=await conn.fetch("SELECT * FROM finding_records WHERE review_id=$1",review_id)
            return await _publish(conn,existing,[_finding_from_row(r) for r in saved],github_client)
        should_post,reason=decide_route(findings,overall_confidence,diff,threshold,review_blockers)
        if should_post and any(f.confidence_components.get("empirical_probability") is None for f in findings):
            should_post,reason=False,"uncalibrated_confidence"
        if not settings.auto_post:
            should_post,reason=False,reason or "manual_approval_required"
        if should_post and any(f.confidence_components.get("empirical_probability",0)<threshold for f in findings):
            should_post,reason=False,"calibrated_confidence_below_threshold"
        async with conn.transaction():
            await conn.execute("""INSERT INTO pr_review_records
                (id,repo,pr_number,head_sha,status,overall_confidence,hitl_outcome,review_diff,blockers)
                VALUES($1,$2,$3,$4,'awaiting_approval',$5,'queued',$6,$7::jsonb)
                ON CONFLICT(id) DO UPDATE SET overall_confidence=$5,review_diff=$6,blockers=$7::jsonb""",
                review_id,repo,pr_number,head_sha,overall_confidence,diff,json.dumps(review_blockers or []))
            await conn.execute("DELETE FROM finding_records WHERE review_id=$1",review_id)
            await conn.executemany("""INSERT INTO finding_records
                (review_id,agent_type,severity,category,summary,file_path,line_start,line_end,suggestion,confidence,rationale,evidence,confidence_components,source_agents,suggested_replacement,model_id)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12::jsonb,$13::jsonb,$14::jsonb,$15,$16)""",
                [(review_id,f.agent_type.value,f.severity.value,f.category,f.summary,f.file_path,f.line_start,f.line_end,
                f.suggestion,f.confidence,f.rationale,json.dumps(f.evidence),json.dumps(f.confidence_components),json.dumps(f.source_agents),f.suggested_replacement,f.model_id) for f in findings])
            if not should_post:
                await conn.execute("INSERT INTO hitl_reviews(review_id,reason) VALUES($1,$2)",review_id,reason)
                await _schedule_check(conn,review_id,"action_required",f"Review awaits human approval: {reason}.")
        if not should_post: return "queued"
        record=await conn.fetchrow("SELECT * FROM pr_review_records WHERE id=$1",review_id)
        return await _publish(conn,record,findings,github_client)
    finally: await conn.close()

def _finding_from_row(row):
    data={key:row[key] for key in Finding.model_fields if key in row}
    for key in ("evidence","confidence_components","source_agents"):
        if isinstance(data.get(key),str): data[key]=json.loads(data[key])
    return Finding.model_validate(data)

async def decide_review(review_id:UUID,action:str,actor:str,comment:str,github_client):
    conn=await asyncpg.connect(os.environ["TIGER_DATABASE_URL"],timeout=10,command_timeout=30)
    try:
        await _lock(conn,review_id)
        record=await conn.fetchrow("SELECT * FROM pr_review_records WHERE id=$1",review_id)
        if not record: raise LookupError("Review not found")
        existing=await conn.fetchrow("SELECT * FROM review_decisions WHERE review_id=$1",review_id)
        if existing and existing["action"]!=action: raise ValueError("A different decision was already recorded")
        if record["hitl_outcome"] in ("posted","rejected"): return record["hitl_outcome"]
        if record["hitl_outcome"] not in ("queued","posting","uncertain"):
            raise ValueError("Review is not awaiting a decision")
        async with conn.transaction():
            await conn.execute("INSERT INTO review_decisions(review_id,action,actor,comment) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",review_id,action,actor,comment)
            await conn.execute("UPDATE hitl_reviews SET status=$2,reviewed_by=$3,reviewed_at=now() WHERE review_id=$1",review_id,"approved" if action=="approve" else "rejected",actor)
            if action=="reject":
                await conn.execute("UPDATE pr_review_records SET hitl_outcome='rejected',status='completed',updated_at=now() WHERE id=$1",review_id)
                await _schedule_check(conn,review_id,"neutral","Operator rejected the generated review.")
        from backend.orchestrator.langgraph_engine import production_engine
        async with production_engine() as engine:
            await engine.human_decision(str(review_id),action)
        if action=="reject": return "rejected"
        findings=[_finding_from_row(r) for r in await conn.fetch("SELECT * FROM finding_records WHERE review_id=$1",review_id)]
        return await _publish(conn,record,findings,github_client)
    finally: await conn.close()
