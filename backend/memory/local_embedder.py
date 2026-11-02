"""CPU embeddings with explicit model download and no hosted embedding API."""
from __future__ import annotations

import asyncio
import threading
from functools import lru_cache

from backend.memory.embedder import EmbeddingUsage, FakeEmbeddingClient
from backend.settings import get_settings

_load_lock = threading.Lock()


@lru_cache(maxsize=2)
def _load_model(name: str, revision: str, cache: str, local_only: bool):
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(name, revision=revision, cache_folder=cache,
                               local_files_only=local_only, device="cpu",
                               trust_remote_code=False)


class LocalEmbeddingClient:
    def __init__(self, *, download: bool = False):
        self.settings = get_settings()
        self.download = download
        self.last_usage = None
        self.dimensions = self.settings.embedding_dimensions
        self.model_id = f"{self.settings.embedding_model}@{self.settings.embedding_revision}"

    def _embed(self, texts: list[str]) -> list[list[float]]:
        import numpy as np
        # Serialize initialization so four specialists don't load four model copies.
        with _load_lock:
            model = _load_model(self.settings.embedding_model, self.settings.embedding_revision,
                                self.settings.model_cache, not self.download)
        if model.get_embedding_dimension() != self.dimensions:
            raise ValueError("Configured embedding dimension does not match the local model")
        tokenizer = model.tokenizer
        window = model.max_seq_length - tokenizer.num_special_tokens_to_add(pair=False)
        windows, owners, weights = [], [], []
        token_count = 0
        for owner, text in enumerate(texts):
            tokens = tokenizer.encode(text, add_special_tokens=False, truncation=False)
            token_count += len(tokens)
            for start in range(0, max(1, len(tokens)), window):
                part = tokens[start:start + window]
                windows.append(tokenizer.decode(part, skip_special_tokens=True))
                owners.append(owner)
                weights.append(max(1, len(part)))
        if not windows:
            return []
        encoded = model.encode(windows, batch_size=32, normalize_embeddings=True,
                               convert_to_numpy=True, show_progress_bar=False)
        merged = np.zeros((len(texts), self.dimensions), dtype=np.float32)
        for owner, weight, vector in zip(owners, weights, encoded, strict=True):
            merged[owner] += weight * vector
        norms = np.linalg.norm(merged, axis=1, keepdims=True)
        merged /= np.maximum(norms, 1e-12)
        self.last_usage = EmbeddingUsage(self.model_id, token_count, 0.0)
        return merged.tolist()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await asyncio.to_thread(self._embed, texts)


def embedding_client():
    if get_settings().embedding_provider == "fake":
        return FakeEmbeddingClient()
    return LocalEmbeddingClient()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Prepare or verify the CPU embedding model")
    parser.add_argument("--download", action="store_true", help="Allow the initial Hugging Face download")
    args = parser.parse_args()
    client = LocalEmbeddingClient(download=args.download)
    vectors = asyncio.run(client.embed(["Validate local code retrieval embeddings."]))
    print(f"Ready: {client.model_id}, {len(vectors[0])} dimensions, CPU, API cost $0")
