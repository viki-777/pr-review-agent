"""Atomic shared spend reservations. Unsettled calls remain charged at their ceiling."""
import os
import uuid
from decimal import Decimal
import asyncpg
from backend.economics.budget import BudgetExceededError

async def reserve(review_id,agent,amount,cap):
    identity=uuid.uuid4()
    conn=await asyncpg.connect(os.environ["TIGER_DATABASE_URL"],timeout=10)
    try:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(6138924)")
            spent=await conn.fetchval("""SELECT COALESCE(sum(COALESCE(actual_usd,reserved_usd)),0)
                FROM budget_reservations WHERE created_at>=now()-interval '24 hours'""")
            if spent+Decimal(str(amount))>Decimal(str(cap)):
                raise BudgetExceededError("Rolling 24-hour reservation limit reached")
            await conn.execute("INSERT INTO budget_reservations(id,review_id,agent,reserved_usd) VALUES($1,$2,$3,$4)",identity,review_id,agent,Decimal(str(amount)))
        return identity
    finally: await conn.close()

async def settle(identity,actual):
    conn=await asyncpg.connect(os.environ["TIGER_DATABASE_URL"],timeout=10)
    try:
        await conn.execute("UPDATE budget_reservations SET actual_usd=$2,settled_at=now() WHERE id=$1 AND settled_at IS NULL",identity,Decimal(str(actual)))
    finally: await conn.close()
