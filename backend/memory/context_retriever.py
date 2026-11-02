"""Hybrid retrieval (design doc 3.5): DiskANN vector search + FTS keyword
search over `code_chunks`, merged by reciprocal rank fusion. Pure vector
search finds meaning but misses exact identifiers; pure keyword search finds
exact strings but misses semantic relevance — RRF combines the two rankings
by position, so the lanes never need comparable score scales.
"""
from __future__ import annotations
import asyncio

from backend.memory.embedder import EmbeddingClient
from backend.memory.tiger_client import TigerMemoryClient

RRF_K = 60  # ponytail: the constant from the original RRF paper (Cormack et al.); not tuned for this corpus


def _rrf_merge(ranked_id_lists: list[list[str]], top_k: int) -> list[str]:
    """Each inner list is chunk ids, best-first. Fused score per id is the
    sum of 1/(RRF_K + rank) across every list it appears in; ids absent from
    a list get no contribution from it. Plain reciprocal rank fusion --
    highest summed score wins, full stop.

    Reverted: an earlier remediation guaranteed each lane's own #1 hit a
    slot in the result, ahead of the rest of the top_k filled by fused
    score. That broke in both directions -- a garbage single-lane result
    could displace a genuine both-lane consensus hit entirely at small
    top_k (and outrank it even at larger top_k despite roughly half the
    fused score), and the guarantee only ever covered a lane's literal
    rank 1, so a real hit sitting at keyword-lane rank 2 still got no
    protection and dropped out -- the original defect, relocated rather
    than fixed. Plain RRF has no per-lane guarantee at all: whether a
    single-lane hit survives into the fused top_k depends on how many
    higher-scoring both-lane (or same-lane) results outrank it and how
    large top_k is. See `tests/test_context_retriever.py` for what property
    that leaves us able to assert honestly."""
    scores: dict[str, float] = {}
    for ranked_ids in ranked_id_lists:
        for rank, chunk_id in enumerate(ranked_ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)

    ranked = sorted(scores, key=lambda cid: scores[cid], reverse=True)
    return ranked[:top_k]


class ContextRetriever:
    def __init__(self, tiger_client: TigerMemoryClient, embedding_client: EmbeddingClient):
        self._tiger = tiger_client
        self._embed = embedding_client

    @property
    def last_usage(self):
        """Exposes the embedding client's usage from the most recent
        `vector_search` call -- `base_agent.review()` reads this (duck-
        typed, same pattern as `LLMClient.last_usage`) right after
        `retrieve_context` returns, to emit a real `embedding.call` cost
        event instead of leaving embedding spend uncounted."""
        return getattr(self._embed, "last_usage", None)

    async def vector_search(self, repo: str, query: str, top_k: int) -> list[dict]:
        embedding = (await self._embed.embed([query]))[0]
        rows = await self._tiger.vector_search(repo, embedding, top_k)
        return [dict(r) for r in rows]

    async def keyword_search(self, repo: str, query: str, top_k: int) -> list[dict]:
        rows = await self._tiger.keyword_search(repo, query, top_k)
        return [dict(r) for r in rows]

    async def retrieve(self, repo: str, query: str, top_k: int = 5, revision=None) -> list[dict]:
        """Run both lanes at `top_k` each and fuse by plain RRF (see
        `_rrf_merge`), truncated back to `top_k`."""
        before = await self._tiger.verify_revision(repo,revision) if revision and self._tiger.model_id else None
        vector_rows, keyword_rows = await asyncio.gather(
            self.vector_search(repo, query, top_k), self.keyword_search(repo, query, top_k)
        )
        if before and await self._tiger.verify_revision(repo,revision) != before:
            raise ValueError("Repository index changed during retrieval")

        by_id = {str(r["id"]): r for r in vector_rows}
        by_id.update({str(r["id"]): r for r in keyword_rows})

        fused_ids = _rrf_merge(
            [[str(r["id"]) for r in vector_rows], [str(r["id"]) for r in keyword_rows]],
            top_k,
        )
        return [by_id[cid] for cid in fused_ids]
