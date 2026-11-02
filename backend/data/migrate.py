"""Apply additive November migrations and official LangGraph checkpoint schema."""
import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit
import asyncpg

async def migrate(bootstrap=False):
    dsn = os.environ.get("TIGER_DATABASE_URL")
    if not dsn:
        raise SystemExit("TIGER_DATABASE_URL is not configured. Add it to .env and retry.")
    endpoint = urlsplit(dsn)
    host = endpoint.hostname or "configured database host"
    port = endpoint.port or 5432
    try:
        conn = await asyncpg.connect(dsn, timeout=10)
    except (TimeoutError, OSError) as error:
        raise SystemExit(
            f"Cannot reach PostgreSQL at {host}:{port}. "
            "Start/resume the database service, verify its current connection string and "
            "network access, then retry the migration. "
            f"Connection error: {type(error).__name__}."
        ) from None
    try:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(78126234)")
            root = Path(__file__).resolve().parents[2] / "scripts" / "migrations"
            if bootstrap:
                exists = await conn.fetchval("SELECT to_regclass('agent_events')")
                if exists:
                    raise ValueError("Bootstrap requires a fresh database; use migrations only on existing installs")
                await conn.execute((root.parent / "bootstrap-postgres.sql").read_text(encoding="utf-8"))
            for path in sorted(root.glob("2026-11-*.sql")):
                await conn.execute(path.read_text(encoding="utf-8"))
                print(f"Applied {path.name}")
    finally: await conn.close()
    from backend.orchestrator.langgraph_engine import setup_checkpoints
    await setup_checkpoints()
    print("PostgreSQL checkpoints ready")

if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--bootstrap",action="store_true",help="Initialize a fresh PostgreSQL database")
    asyncio.run(migrate(parser.parse_args().bootstrap))
