"""Fetch and index an immutable GitHub repository snapshot without a local clone."""
from __future__ import annotations

import io
import os
import stat
import zipfile
from pathlib import PurePosixPath

import asyncpg
import httpx

from backend.data.ingestion import EXCLUDED, EXTENSIONS, ingest_snapshot
from backend.integrations.github_auth import github_token
from backend.memory.local_embedder import LocalEmbeddingClient

MAX_ARCHIVE_BYTES = 25_000_000
MAX_UNPACKED_BYTES = 100_000_000
MAX_FILES = 5_000
MAX_FILE_BYTES = 1_000_000


def _archive_files(payload: bytes, extensions: tuple[str, ...] = EXTENSIONS) -> dict[str, str]:
    files: dict[str, str] = {}
    unpacked = 0
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = [member for member in archive.infolist() if not member.is_dir()]
        if len(members) > MAX_FILES:
            raise ValueError("GitHub archive contains too many files")
        for member in members:
            unpacked += member.file_size
            if unpacked > MAX_UNPACKED_BYTES:
                raise ValueError("GitHub archive is too large after decompression")
            mode = member.external_attr >> 16
            if stat.S_ISLNK(mode) or member.file_size > MAX_FILE_BYTES:
                continue
            parts = PurePosixPath(member.filename).parts
            if len(parts) < 2:
                continue
            relative = PurePosixPath(*parts[1:])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("Unsafe path in GitHub archive")
            if any(part in EXCLUDED for part in relative.parts[:-1]):
                continue
            if relative.suffix not in extensions:
                continue
            name = relative.name
            if name.startswith(".env") or name.endswith((".pem", ".key")):
                continue
            try:
                files[relative.as_posix()] = archive.read(member).decode("utf-8")
            except UnicodeDecodeError:
                continue
    return files


async def ensure_github_snapshot(repo: str, revision: str) -> int:
    """Ensure the exact base commit is available to retrieval, fetching only when stale."""
    embedder = LocalEmbeddingClient()
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"], timeout=10)
    try:
        ready = await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM repository_snapshots
            WHERE repo=$1 AND model_id=$2 AND revision=$3 AND status='ready')""",
            repo, embedder.model_id, revision)
    finally:
        await conn.close()
    if ready:
        return 0

    token = await github_token(repo)
    url = f"https://api.github.com/repos/{repo}/zipball/{revision}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = bytearray()
    timeout = httpx.Timeout(60, connect=15)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        async with client.stream("GET", url, headers=headers) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > MAX_ARCHIVE_BYTES:
                    raise ValueError("GitHub archive download exceeds the configured limit")
    files = _archive_files(bytes(data))
    if not files:
        raise ValueError("GitHub snapshot contains no indexable source files")
    return await ingest_snapshot(repo, files, embedder, revision)
