"""The embedding seam (mirrors `agents/base_agent.py`'s `LLMClient` Protocol).

The production implementation is `local_embedder.LocalEmbeddingClient`.
This module keeps only the protocol and the deterministic 256-dimensional
fake used by legacy/offline tests; production vectors live in the separate
384-dimensional versioned index.

Every test in this milestone uses `FakeEmbeddingClient`. It is deterministic
and offline: a word's vector is a unit-normalized Gaussian drawn from a seed
derived from the word itself (stdlib `hashlib` + `random.Random`, no network,
no numpy). A chunk's embedding is the normalized mean of its words' vectors —
a bag-of-words model. Shared vocabulary pulls two texts together in this fake
vector space, exactly as it would with a real embedding model, EXCEPT this
fake has no synonymy/stemming: "retrying" and "retry" are unrelated vectors
here, where a real model would place them close together.

ponytail: real embedding models are ceiling above this — bag-of-words with
random per-word vectors can't capture true meaning, only vocabulary overlap.
Good enough to prove the retrieval *pipeline* (vector search finds shared-
vocabulary text; FTS finds exact tokens vector search under-ranks); would
need swapping for the real semantic behaviour the design doc actually wants.
"""
from __future__ import annotations

import hashlib
import math
import random
import re
from dataclasses import dataclass
from typing import Protocol

DIM = 256
_WORD_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")

@dataclass(frozen=True)
class EmbeddingUsage:
    """Mirrors `base_agent.LLMUsage`'s shape/purpose for the embedding call
    (D2a: the one thing allowed to spend real money) -- kept as its own
    tiny type here rather than importing `agents.base_agent.LLMUsage` so
    `memory/` doesn't gain a dependency on `agents/`."""

    model: str
    tokens_in: int
    cost_usd: float


class EmbeddingClient(Protocol):
    last_usage: "EmbeddingUsage | None"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one DIM-length vector per input text, same order."""
        ...


def _word_vector(word: str) -> list[float]:
    seed = int(hashlib.sha256(word.encode()).hexdigest(), 16) % (2**32)
    rng = random.Random(seed)
    v = [rng.gauss(0.0, 1.0) for _ in range(DIM)]
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def _normalize(v: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


class FakeEmbeddingClient:
    """Deterministic, offline bag-of-words embedding. See module docstring."""

    def __init__(self) -> None:
        self.last_usage: EmbeddingUsage | None = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        # Honest, not fake-honest: genuinely free, so it says so -- same
        # fix as FakeLLMClient.last_usage, for the same reason.
        self.last_usage = EmbeddingUsage(
            model="fake-deterministic-embedding", tokens_in=0, cost_usd=0.0
        )
        out = []
        for text in texts:
            words = _WORD_RE.findall(text.lower())
            if not words:
                out.append([0.0] * DIM)
                continue
            vecs = [_word_vector(w) for w in words]
            mean = [sum(v[i] for v in vecs) / len(vecs) for i in range(DIM)]
            out.append(_normalize(mean))
        return out
