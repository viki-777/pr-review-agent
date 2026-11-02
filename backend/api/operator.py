"""Authenticated operator API. Secrets stay on the server, decisions are audited."""
import hmac
import os
from typing import Literal
from uuid import UUID
import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from backend.hitl.gate import decide_review
from backend.integrations.github_client import GitHubReviewClient, AmbiguousPost
from backend.job_queue.diff_fetcher import StaleReview
from backend.settings import get_settings

async def operator(authorization: str = Header(default="")):
    expected=os.getenv("HITL_API_TOKEN","")
    if len(expected)<32 or not hmac.compare_digest(authorization,f"Bearer {expected}"):
        raise HTTPException(401,"operator authentication required")
    return os.getenv("HITL_OPERATOR_NAME","operator")

router=APIRouter(prefix="/operator",dependencies=[Depends(operator)])
async def connection():
    return await asyncpg.connect(os.environ["TIGER_DATABASE_URL"],timeout=10)
def allowed(repo):
    repos=get_settings().allowed_repos
    if repos and repo.lower() not in {r.lower() for r in repos}:
        raise HTTPException(403,"repository is outside operator scope")

class Decision(BaseModel):
    action: Literal["approve","reject"]
    comment: str = Field(min_length=1,max_length=4000)

class Feedback(BaseModel):
    disputed: bool
    comment: str = Field(min_length=1,max_length=4000)

class Rule(BaseModel):
    repo: str
    agent: Literal["security","quality","tests","docs"] | None = None
    instruction: str = Field(min_length=1,max_length=2000)
    active: bool = False

@router.get("/reviews")
async def reviews():
    conn=await connection()
    try:
        rows=await conn.fetch("""SELECT id,repo,pr_number,head_sha,status,hitl_outcome,blockers,created_at
            FROM pr_review_records WHERE hitl_outcome IN ('queued','uncertain','posting')
            AND ($1::text[]='{}' OR lower(repo)=ANY($1)) ORDER BY created_at LIMIT 100""",[r.lower() for r in get_settings().allowed_repos])
        return [dict(r) for r in rows]
    finally: await conn.close()

@router.post("/reviews/{review_id}/decision")
async def decision(review_id:UUID,body:Decision,actor=Depends(operator)):
    conn=await connection()
    try:
        repo=await conn.fetchval("SELECT repo FROM pr_review_records WHERE id=$1",review_id)
        if not repo: raise HTTPException(404,"review not found")
        allowed(repo)
    finally: await conn.close()
    try:
        outcome=await decide_review(review_id,body.action,actor,body.comment,GitHubReviewClient())
        return {"outcome":outcome}
    except StaleReview:
        raise HTTPException(409,"PR changed or closed; review the current commit") from None
    except AmbiguousPost:
        raise HTTPException(409,"Posting outcome is uncertain; reconcile the GitHub review before retrying") from None
    except ValueError:
        raise HTTPException(409,"review already has a conflicting decision") from None

@router.post("/findings/{finding_id}/feedback")
async def feedback(finding_id:UUID,body:Feedback,actor=Depends(operator)):
    conn=await connection()
    try:
        repo=await conn.fetchval("SELECT r.repo FROM finding_records f JOIN pr_review_records r ON r.id=f.review_id WHERE f.id=$1",finding_id)
        if not repo: raise HTTPException(404,"finding not found")
        allowed(repo)
        identity=await conn.fetchval("INSERT INTO hitl_feedback(finding_id,developer,disputed,comment) VALUES($1,$2,$3,$4) RETURNING id",finding_id,actor,body.disputed,body.comment)
        return {"id":str(identity)}
    finally: await conn.close()

@router.post("/rules")
async def rule(body:Rule,actor=Depends(operator)):
    allowed(body.repo)
    conn=await connection()
    try:
        identity=await conn.fetchval("INSERT INTO repository_rules(repo,agent,instruction,active,created_by) VALUES($1,$2,$3,$4,$5) RETURNING id",body.repo,body.agent,body.instruction,body.active,actor)
        return {"id":str(identity)}
    finally: await conn.close()

@router.post("/jobs/{job_id}/retry")
async def retry_job(job_id:UUID):
    conn=await connection()
    try:
        row=await conn.fetchrow("SELECT * FROM review_jobs WHERE id=$1",job_id)
        if not row: raise HTTPException(404,"job not found")
        allowed(row['repo'])
        updated=await conn.fetchval("UPDATE review_jobs SET status='retry',attempts=0,available_at=now(),last_error=NULL WHERE id=$1 AND status='dead' RETURNING id",job_id)
        if not updated: raise HTTPException(409,"only dead-letter jobs can be retried")
        return {"status":"retry"}
    finally: await conn.close()
