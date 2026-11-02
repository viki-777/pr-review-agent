"""Incremental AST index with atomic per-file replacement and deleted-file cleanup."""
from __future__ import annotations
import asyncio
import hashlib
import os
import subprocess
from pathlib import Path
import asyncpg
from backend.data.chunking import chunk_source
from backend.memory.embedder import EmbeddingClient
from backend.memory.tiger_client import vector_literal

MAX_CHUNK_CHARS = 1800
EXCLUDED = {".git", ".venv", "venv", "node_modules", ".next", ".cache", "__pycache__", "dist", "build", "coverage"}
EXTENSIONS = (".py", ".ts", ".tsx", ".js", ".jsx", ".md", ".json", ".yaml", ".yml", ".sql")
def _dsn(): return os.environ["TIGER_DATABASE_URL"]
def chunk_file(content: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    return [c.content for c in chunk_source("text.txt", content, max_chars)]

async def ingest_file(repo: str, path: str, content: str, embedding_client: EmbeddingClient) -> int:
    # Legacy test embeddings stay in their own table; production always uses local384.
    local = hasattr(embedding_client, "model_id")
    model_id = getattr(embedding_client, "model_id", "fake")
    table = "local_code_chunks" if local else "code_chunks"
    chunks = chunk_source(path, content)
    digest = hashlib.sha256(content.encode()).hexdigest()
    conn = await asyncpg.connect(_dsn())
    try:
        async with conn.transaction():
            # Concurrent ingesters for one file serialize before checking its hash.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"{repo}:{path}:{model_id}")
            if local:
                previous = await conn.fetchval("SELECT content_hash FROM local_file_index WHERE repo=$1 AND path=$2 AND model_id=$3", repo, path, model_id)
                if previous == digest:
                    return 0
            vectors = await embedding_client.embed([c.content for c in chunks]) if chunks else []
            if len(vectors) != len(chunks):
                raise ValueError("Embedding provider returned an incomplete batch")
            dimensions = 384 if local else 256
            if any(len(v) != dimensions for v in vectors):
                raise ValueError("Embedding dimension does not match index")
            if local:
                await conn.execute("DELETE FROM local_code_chunks WHERE repo=$1 AND path=$2 AND model_id=$3", repo, path, model_id)
                await conn.executemany("""INSERT INTO local_code_chunks
                    (repo,path,model_id,chunk_index,symbol,line_start,line_end,content,embedding)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9::vector)""",
                    [(repo,path,model_id,i,c.symbol,c.line_start,c.line_end,c.content,vector_literal(v)) for i,(c,v) in enumerate(zip(chunks,vectors,strict=True))])
                await conn.execute("""INSERT INTO local_file_index(repo,path,model_id,content_hash)
                    VALUES($1,$2,$3,$4) ON CONFLICT(repo,path,model_id) DO UPDATE
                    SET content_hash=EXCLUDED.content_hash,indexed_at=now()""", repo,path,model_id,digest)
            else:
                await conn.execute(f"DELETE FROM {table} WHERE repo=$1 AND path=$2", repo,path)
                await conn.executemany("""INSERT INTO code_chunks(repo,path,chunk_index,content,embedding)
                    VALUES($1,$2,$3,$4,$5::vector)""",
                    [(repo,path,i,c.content,vector_literal(v)) for i,(c,v) in enumerate(zip(chunks,vectors,strict=True))])
    finally:
        await conn.close()
    return len(chunks)

async def ingest_snapshot(repo: str, files: dict[str, str], embedding_client: EmbeddingClient,
                          revision: str) -> int:
    """Atomically publish a repository snapshot supplied by a remote source."""
    if not revision or revision == "working-tree":
        raise ValueError("Remote snapshots require an immutable revision")
    if not hasattr(embedding_client, "model_id"):
        raise ValueError("Remote snapshots require the production local embedding model")
    model_id = embedding_client.model_id
    lock = await asyncpg.connect(_dsn())
    try:
        await lock.execute("SELECT pg_advisory_lock(hashtextextended($1, 1))", repo)
        current = await lock.fetchrow(
            "SELECT revision,status FROM repository_snapshots WHERE repo=$1 AND model_id=$2",
            repo, model_id,
        )
        if current and current["revision"] == revision and current["status"] == "ready":
            return 0
        await lock.execute("""INSERT INTO repository_snapshots(repo,model_id,revision,status)
            VALUES($1,$2,$3,'indexing') ON CONFLICT(repo,model_id) DO UPDATE
            SET revision=EXCLUDED.revision,status='indexing',updated_at=now()""",
            repo, model_id, revision)
        total = 0
        try:
            for path, content in sorted(files.items()):
                total += await ingest_file(repo, path, content, embedding_client)
            seen = list(files)
            async with lock.transaction():
                await lock.execute("DELETE FROM local_code_chunks WHERE repo=$1 AND model_id=$2 AND NOT(path=ANY($3::text[]))",
                                   repo, model_id, seen)
                await lock.execute("DELETE FROM local_file_index WHERE repo=$1 AND model_id=$2 AND NOT(path=ANY($3::text[]))",
                                   repo, model_id, seen)
                await lock.execute("UPDATE repository_snapshots SET status='ready',revision=$3,updated_at=now() WHERE repo=$1 AND model_id=$2",
                                   repo, model_id, revision)
        except Exception:
            await lock.execute("UPDATE repository_snapshots SET status='failed',updated_at=now() WHERE repo=$1 AND model_id=$2",
                               repo, model_id)
            raise
        return total
    finally:
        await lock.close()

async def ingest_repo(repo: str, root: Path, embedding_client: EmbeddingClient, extensions: tuple[str,...] = EXTENSIONS) -> int:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Repository root must be a directory")
    revision = "working-tree"
    try:
        head=subprocess.run(["git","-C",str(root),"rev-parse","HEAD"],capture_output=True,text=True,check=True).stdout.strip()
        dirty=subprocess.run(["git","-C",str(root),"status","--porcelain"],capture_output=True,text=True,check=True).stdout.strip()
        if not dirty: revision=head
    except (OSError,subprocess.CalledProcessError):
        pass
    total, seen = 0, []
    tracked = None
    try:
        listing=subprocess.run(["git","-C",str(root),"ls-files","--cached","--others","--exclude-standard","-z"],capture_output=True,text=True,check=True)
        tracked=set(listing.stdout.split('\0'))
    except (OSError,subprocess.CalledProcessError):
        pass
    # A repository-wide lock prevents overlapping snapshots from pruning each other.
    lock = await asyncpg.connect(_dsn())
    try:
        await lock.execute("SELECT pg_advisory_lock(hashtextextended($1, 1))", repo)
        if hasattr(embedding_client,"model_id"):
            await lock.execute("""INSERT INTO repository_snapshots(repo,model_id,revision,status)
                VALUES($1,$2,$3,'indexing') ON CONFLICT(repo,model_id) DO UPDATE
                SET revision=$3,status='indexing',updated_at=now()""",repo,embedding_client.model_id,revision)
        for directory, folders, files in os.walk(root, followlinks=False):
            folders[:] = [f for f in folders if f not in EXCLUDED and not Path(directory,f).is_symlink()]
            for name in sorted(files):
                path = Path(directory,name)
                if path.suffix not in extensions or path.is_symlink():
                    continue
                rel = path.relative_to(root).as_posix()
                if tracked is not None and rel not in tracked:
                    continue
                if name.startswith('.env') or name.endswith(('.pem','.key')):
                    continue
                if path.stat().st_size > 1_000_000:
                    continue
                try:
                    content = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                seen.append(rel)
                total += await ingest_file(repo,rel,content,embedding_client)
        if hasattr(embedding_client,"model_id"):
            if revision != "working-tree":
                final_head=subprocess.run(["git","-C",str(root),"rev-parse","HEAD"],capture_output=True,text=True,check=True).stdout.strip()
                dirty=subprocess.run(["git","-C",str(root),"status","--porcelain"],capture_output=True,text=True,check=True).stdout.strip()
                if dirty or final_head!=revision:
                    revision="working-tree"
            async with lock.transaction():
                await lock.execute("DELETE FROM local_code_chunks WHERE repo=$1 AND model_id=$2 AND NOT(path=ANY($3::text[]))", repo,embedding_client.model_id,seen)
                await lock.execute("DELETE FROM local_file_index WHERE repo=$1 AND model_id=$2 AND NOT(path=ANY($3::text[]))", repo,embedding_client.model_id,seen)
                await lock.execute("UPDATE repository_snapshots SET status='ready',revision=$3,updated_at=now() WHERE repo=$1 AND model_id=$2",repo,embedding_client.model_id,revision)
    finally:
        await lock.close()
    return total

if __name__ == "__main__":
    import argparse
    from backend.memory.local_embedder import LocalEmbeddingClient
    parser = argparse.ArgumentParser(description="Index local source using CPU embeddings (no embedding API key)")
    parser.add_argument("path")
    parser.add_argument("--repo",required=True)
    parser.add_argument("--extensions",nargs="+",default=list(EXTENSIONS))
    args = parser.parse_args()
    count = asyncio.run(ingest_repo(args.repo,Path(args.path),LocalEmbeddingClient(),tuple(args.extensions)))
    print(f"Indexed {count} changed chunks; unchanged files skipped.")
