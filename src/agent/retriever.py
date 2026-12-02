"""Retriever (D9.4 / #21): hybrid vector dot-product + substring/keyword, RRF fusion.

Vectors are L2-normalized at write, so cosine == dot product (numpy). Tenant =
topic_id scoping on every query. Cross-worker safety: the ready index_version is
read from DB each call; an in-process cache keyed by (topic, version) is
invalidated whenever the DB version differs. In-flight turns may pin a version.
BM25 / sqlite-vec are seams left for later (not implemented).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .context import keyword_score
from .embedder import EmbedderClient
from .storage.repo import Repo, unpack_vector

RRF_K = 60


@dataclass
class RetrievalHit:
    chunk_id: str
    score: float
    vec_score: float
    kw_score: int


class Retriever:
    def __init__(self, repo: Repo, embedder: EmbedderClient, top_k: int = 5):
        self.repo = repo
        self.embedder = embedder
        self.top_k = top_k
        self._cache: dict[tuple[str, int], dict] = {}

    def cache_version(self, topic_id: str) -> int | None:
        versions = [v for (t, v) in self._cache if t == topic_id]
        return max(versions) if versions else None

    def _load(self, topic_id: str, version: int) -> dict | None:
        key = (topic_id, version)
        if key in self._cache:
            return self._cache[key]
        meta = self.repo.get_index(topic_id, version)
        if meta is None or meta["status"] != "ready":
            return None
        ids = self.repo.get_index_entries(topic_id, version)
        chunks = {c["id"]: c for c in self.repo.get_chunks_by_ids(ids)}
        vecs, kept = [], []
        for cid in ids:
            v = self.repo.get_embedding(cid, meta["embedder_version"])
            if v is None or cid not in chunks:
                continue
            vecs.append(v)
            kept.append(cid)
        if not kept:
            return None
        entry = {"ids": kept, "matrix": np.asarray(vecs, dtype=np.float32),
                 "chunks": chunks, "dim": meta["dim"]}
        self._cache[key] = entry
        return entry

    async def retrieve(self, topic_id: str, query: str, top_k: int | None = None,
                       turn_id: str | None = None, conversation_id: str | None = None,
                       source: str = "preselect", pinned_version: int | None = None) -> list[RetrievalHit]:
        k = top_k or self.top_k
        ready = self.repo.get_ready_index(topic_id)  # per-query cross-worker check
        version = pinned_version if pinned_version is not None else (ready["index_version"] if ready else None)
        if version is None:
            self.repo.record_retrieval_event(topic_id, query, [], source, turn_id, conversation_id,
                                             None, degraded=True)
            return []
        # invalidate stale cache if DB moved on (and not pinned)
        if pinned_version is None and self.cache_version(topic_id) not in (None, version):
            self._cache = {key: val for key, val in self._cache.items() if key[0] != topic_id}
        entry = self._load(topic_id, version)
        if entry is None:
            self.repo.record_retrieval_event(topic_id, query, [], source, turn_id, conversation_id,
                                             version, degraded=True)
            return []

        qvec = np.asarray((await self.embedder.embed([query]))[0], dtype=np.float32)
        norm = np.linalg.norm(qvec) or 1.0
        qvec = qvec / norm
        vec_scores = entry["matrix"] @ qvec  # normalized => cosine == dot

        kw_scores = []
        for cid in entry["ids"]:
            meta = entry["chunks"][cid].get("meta") or {}
            if isinstance(meta, str):
                import json
                meta = json.loads(meta)
            kw_scores.append(keyword_score(meta.get("keywords", []), meta.get("title"), query))

        vec_rank = np.argsort(-vec_scores)
        kw_rank = sorted(range(len(kw_scores)), key=lambda i: -kw_scores[i])
        fused: dict[int, float] = {}
        for rank, i in enumerate(vec_rank):
            fused[int(i)] = fused.get(int(i), 0.0) + 1.0 / (RRF_K + rank + 1)
        for rank, i in enumerate(kw_rank):
            fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
        order = sorted(fused, key=lambda i: -fused[i])[:k]

        hits = [RetrievalHit(chunk_id=entry["ids"][i], score=fused[i],
                             vec_score=float(vec_scores[i]), kw_score=kw_scores[i]) for i in order]
        self.repo.record_retrieval_event(
            topic_id, query, [{"chunk_id": h.chunk_id, "score": round(h.score, 6)} for h in hits],
            source, turn_id, conversation_id, version, degraded=False)
        return hits
