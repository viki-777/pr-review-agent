"""Repository-scoped procedural rules and recent human decisions, treated as data."""
import os
import asyncpg

async def retrieve_review_memory(repo,agent):
    conn=await asyncpg.connect(os.environ["TIGER_DATABASE_URL"],timeout=10)
    try:
        rules=await conn.fetch("""SELECT id,instruction FROM repository_rules
            WHERE repo=$1 AND active AND (agent IS NULL OR agent=$2)
            ORDER BY created_at DESC LIMIT 5""",repo,agent)
        feedback=await conn.fetch("""SELECT f.category,f.summary,h.disputed,h.comment
            FROM hitl_feedback h JOIN finding_records f ON f.id=h.finding_id
            JOIN pr_review_records r ON r.id=f.review_id
            WHERE r.repo=$1 AND f.agent_type=$2 ORDER BY h.created_at DESC LIMIT 5""",repo,agent)
        return {"rules":[dict(r) for r in rules],"feedback":[dict(f) for f in feedback]}
    finally: await conn.close()
