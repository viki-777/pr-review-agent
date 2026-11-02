"""Read-only dependency checks. Never print credentials, DSNs or provider errors."""
import asyncio
import os
import asyncpg
from redis.asyncio import Redis

async def check():
    from backend.settings import get_settings
    settings = get_settings()
    print(f"Configuration: LLM={settings.llm_provider}, embeddings={settings.embedding_provider}")
    failures = 0
    for name in ("database", "redis"):
        client = None
        try:
            if name == "database":
                client = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"], timeout=8)
                await client.fetchval("SELECT 1")
            else:
                client = Redis.from_url(os.environ["REDIS_URL"], socket_connect_timeout=8, socket_timeout=8)
                await client.ping()
            print(f"{name}: reachable")
        except Exception as error:
            print(f"{name}: {type(error).__name__}")
            failures += 1
        finally:
            if client:
                await (client.close() if name == "database" else client.aclose())
    return failures

if __name__ == "__main__":
    raise SystemExit(asyncio.run(check()))
