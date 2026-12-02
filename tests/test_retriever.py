"""#21 Retriever: hybrid dot+keyword, tenant scoping, cross-worker version check, audit."""
from __future__ import annotations

import asyncio

from agent.embedder import FakeEmbedder
from agent.indexer import build_index
from agent.retriever import Retriever


def _built(repo):
    asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic"))
    return Retriever(repo, FakeEmbedder(dim=8), top_k=5)


def test_vector_self_match_and_scores_bounded(repo):
    r = _built(repo)
    chunks = repo.list_topic_chunks("t-quadratic", repo.get_ready_index("t-quadratic")["chunker_version"])
    target = chunks[2]
    hits = asyncio.run(r.retrieve("t-quadratic", target["text"]))
    self_hit = [h for h in hits if h.chunk_id == target["id"]]
    assert self_hit and abs(self_hit[0].vec_score - 1.0) < 1e-5
    assert all(-1.0 - 1e-6 <= h.vec_score <= 1.0 + 1e-6 for h in hits)
    assert len(hits) <= 5


def test_keyword_signal_contributes(repo):
    r = _built(repo)
    hits = asyncio.run(r.retrieve("t-quadratic", "韦达定理 两根之和"))
    assert any(h.kw_score > 0 for h in hits)


def test_top_k_limit(repo):
    r = _built(repo)
    hits = asyncio.run(r.retrieve("t-quadratic", "判别式", top_k=2))
    assert len(hits) <= 2


def test_tenant_scoping_and_no_index_degraded(repo):
    r = _built(repo)
    assert asyncio.run(r.retrieve("t-other", "判别式")) == []
    rows = repo.con.execute(
        "SELECT topic_id, degraded, index_version FROM retrieval_events WHERE topic_id='t-other'").fetchall()
    assert rows and rows[0]["degraded"] == 1 and rows[0]["index_version"] is None


def test_cross_worker_version_cache_invalidation(repo):
    r = _built(repo)
    asyncio.run(r.retrieve("t-quadratic", "判别式"))
    assert r.cache_version("t-quadratic") == 1
    asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic"))  # v2
    asyncio.run(r.retrieve("t-quadratic", "判别式"))
    assert r.cache_version("t-quadratic") == 2


def test_pinned_version_uses_old_entries(repo):
    r = _built(repo)
    v1_ids = set(repo.get_index_entries("t-quadratic", 1))
    asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic"))
    hits = asyncio.run(r.retrieve("t-quadratic", "判别式", pinned_version=1))
    assert hits and all(h.chunk_id in v1_ids for h in hits)
    ev = repo.con.execute(
        "SELECT index_version FROM retrieval_events ORDER BY id DESC LIMIT 1").fetchone()
    assert ev["index_version"] == 1


def test_retrieval_events_recorded(repo):
    r = _built(repo)
    asyncio.run(r.retrieve("t-quadratic", "韦达定理", turn_id="tX", conversation_id="cX", source="tool"))
    row = repo.con.execute(
        "SELECT turn_id, conversation_id, source, index_version, degraded, top_k FROM retrieval_events "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert row["turn_id"] == "tX" and row["source"] == "tool"
    assert row["index_version"] == 1 and row["degraded"] == 0
    import json as _j
    assert isinstance(_j.loads(row["top_k"]), list)
