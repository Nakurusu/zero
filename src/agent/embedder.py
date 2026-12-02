"""EmbedderClient seam (D9.2): OpenAI-compat embedding API now; local/other later via injection.

Records model + dim; dim mismatch rejected (prevents silent wrong dot-products).
"""
from __future__ import annotations

import hashlib
from typing import Protocol

from openai import AsyncOpenAI

from .config import Settings

EMBEDDER_VERSION = "emb-v1"


class EmbedderClient(Protocol):
    model: str
    dim: int

    async def embed(self, texts: list[str]) -> list[list[float]]:
        ...


class OpenAICompatEmbedder:
    def __init__(self, settings: Settings):
        self.model = settings.embed_model
        self.dim = settings.embed_dim
        self._client = AsyncOpenAI(api_key=settings.api_key, base_url=settings.base_url, timeout=60.0)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        resp = await self._client.embeddings.create(model=self.model, input=texts)
        vecs = [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
        for v in vecs:
            if len(v) != self.dim:
                raise ValueError(f"embedding dim {len(v)} != configured {self.dim}")
        return vecs

    async def close(self) -> None:
        await self._client.close()


class FakeEmbedder:
    """Deterministic hash-based vectors for unit tests (no API)."""

    def __init__(self, dim: int = 8, model: str = "fake-embed"):
        self.model = model
        self.dim = dim

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    async def close(self) -> None:
        pass

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return [((digest[i % len(digest)] / 255.0) * 2 - 1) for i in range(self.dim)]
