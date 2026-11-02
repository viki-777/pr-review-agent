"""Load development configuration once; tests explicitly opt out."""
import os
from pathlib import Path
import asyncio

# psycopg's async PostgreSQL checkpointer requires selector I/O on Windows.
if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

if os.environ.get("PR_REVIEW_ENV") != "test":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
