"""Minimal async Redis checkpointer for LangGraph (ADR-001's checkpoint store).

ponytail: the official `langgraph-checkpoint-redis` package indexes
checkpoints with RediSearch (FT.CREATE/FT.INFO), which Upstash's managed
Redis does not support (confirmed: FT.INFO -> "Command is not available").
This implements only the subset of `BaseCheckpointSaver` LangGraph's Pregel
loop actually calls (aget_tuple/aput/aput_writes/alist) and stores each
checkpoint as one whole blob per (thread_id, ns, checkpoint_id) instead of
exploding channel values into separately-deduplicated blobs the way
InMemorySaver/RedisSaver do. That dedup is a storage optimization for large
multi-turn histories; our state per review is tiny (four empty Finding
lists), so the simpler whole-blob approach is correct and much less code.
Upgrade path: swap in a Postgres-backed saver (we already run Tiger/Postgres)
if checkpoint volume or size ever makes this matter.
"""
from __future__ import annotations

import pickle
from collections.abc import AsyncIterator, Sequence
from typing import Any

from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)
from langchain_core.runnables import RunnableConfig
from redis.asyncio import Redis


class AsyncRedisCheckpointer(BaseCheckpointSaver[str]):
    """Stores LangGraph checkpoints + pending task writes in plain Redis
    hashes/sorted-sets. No RediSearch, no indexes — works on any Redis,
    including Upstash's managed offering."""

    def __init__(self, redis_url: str, *, prefix: str = "m4"):
        super().__init__()
        self._redis = Redis.from_url(redis_url, decode_responses=False)
        self._prefix = prefix

    def _cp_key(self, thread_id: str, ns: str, cid: str) -> str:
        return f"{self._prefix}:cp:{thread_id}:{ns}:{cid}"

    def _idx_key(self, thread_id: str, ns: str) -> str:
        return f"{self._prefix}:cpz:{thread_id}:{ns}"

    def _writes_key(self, thread_id: str, ns: str, cid: str) -> str:
        return f"{self._prefix}:writes:{thread_id}:{ns}:{cid}"

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        thread_id = config["configurable"]["thread_id"]
        ns = config["configurable"].get("checkpoint_ns", "")
        cid = checkpoint["id"]
        parent_id = config["configurable"].get("checkpoint_id") or ""

        await self._redis.hset(
            self._cp_key(thread_id, ns, cid),
            mapping={
                "checkpoint": pickle.dumps(self.serde.dumps_typed(checkpoint)),
                "metadata": pickle.dumps(
                    self.serde.dumps_typed(get_checkpoint_metadata(config, metadata))
                ),
                "parent": parent_id,
            },
        )
        score = await self._redis.incr(f"{self._prefix}:ctr:{thread_id}:{ns}")
        await self._redis.zadd(self._idx_key(thread_id, ns), {cid: score})

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": ns,
                "checkpoint_id": cid,
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id = config["configurable"]["thread_id"]
        ns = config["configurable"].get("checkpoint_ns", "")
        cid = config["configurable"]["checkpoint_id"]
        key = self._writes_key(thread_id, ns, cid)

        for idx, (channel, value) in enumerate(writes):
            inner_idx = WRITES_IDX_MAP.get(channel, idx)
            field = f"{task_id}:{inner_idx}"
            if inner_idx >= 0 and await self._redis.hexists(key, field):
                continue
            record = pickle.dumps((task_id, channel, self.serde.dumps_typed(value), task_path))
            await self._redis.hset(key, field, record)

    async def _load(self, thread_id: str, ns: str, cid: str) -> CheckpointTuple | None:
        doc = await self._redis.hgetall(self._cp_key(thread_id, ns, cid))
        if not doc:
            return None
        checkpoint = self.serde.loads_typed(pickle.loads(doc[b"checkpoint"]))
        metadata = self.serde.loads_typed(pickle.loads(doc[b"metadata"]))
        parent_id = doc.get(b"parent", b"").decode() or None

        raw_writes = await self._redis.hgetall(self._writes_key(thread_id, ns, cid))
        pending_writes = []
        for record in raw_writes.values():
            wtask_id, channel, typed_value, _task_path = pickle.loads(record)
            pending_writes.append((wtask_id, channel, self.serde.loads_typed(typed_value)))

        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": ns,
                    "checkpoint_id": cid,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=(
                {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": ns,
                        "checkpoint_id": parent_id,
                    }
                }
                if parent_id
                else None
            ),
            pending_writes=pending_writes,
        )

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id = config["configurable"]["thread_id"]
        ns = config["configurable"].get("checkpoint_ns", "")
        cid = get_checkpoint_id(config)
        if not cid:
            top = await self._redis.zrevrange(self._idx_key(thread_id, ns), 0, 0)
            if not top:
                return None
            cid = top[0].decode()
        return await self._load(thread_id, ns, cid)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        thread_id = config["configurable"]["thread_id"]
        ns = config["configurable"].get("checkpoint_ns", "")
        before_id = get_checkpoint_id(before) if before else None

        cids = [c.decode() for c in await self._redis.zrevrange(self._idx_key(thread_id, ns), 0, -1)]
        n = 0
        for cid in cids:
            if before_id and cid >= before_id:
                continue
            tup = await self._load(thread_id, ns, cid)
            if tup is None:
                continue
            if filter and not all(v == tup.metadata.get(k) for k, v in filter.items()):
                continue
            yield tup
            n += 1
            if limit is not None and n >= limit:
                return

    async def aclose(self) -> None:
        await self._redis.aclose()
