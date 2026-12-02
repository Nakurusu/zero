"""#20 resumable build + atomic version publish (fake embedder)."""
from __future__ import annotations

import asyncio

import pytest

from agent.chunker import CHUNKER_VERSION
from agent.embedder import EMBEDDER_VERSION, FakeEmbedder
from agent.indexer import build_index


class FlakyEmbedder(FakeEmbedder):
    def __init__(self, fail_on_call: int, **kw):
        super().__init__(**kw)
        self.calls = 0
        self.fail_on_call = fail_on_call

    async def embed(self, texts):
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise RuntimeError("transient embed failure")
        return await super().embed(texts)


def test_build_ready_and_entries(repo):
    v = asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic", batch=3))
    assert v == 1
    ready = repo.get_ready_index("t-quadratic")
    assert ready["index_version"] == 1 and ready["status"] == "ready"
    chunks = repo.list_topic_chunks("t-quadratic", repo.get_build("t-quadratic", 1)["chunker_version"])
    assert sorted(repo.get_index_entries("t-quadratic", 1)) == sorted(c["id"] for c in chunks)
    b = repo.get_build("t-quadratic", 1)
    assert b["status"] == "ready" and b["embedded_count"] == b["total_count"] == 7
    assert all(repo.get_embedding(c["id"], EMBEDDER_VERSION) is not None for c in chunks)


def test_atomic_swap_old_version_retained(repo):
    asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic"))
    assert repo.get_ready_index("t-quadratic")["index_version"] == 1
    v2 = asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic"))
    assert v2 == 2
    assert repo.get_ready_index("t-quadratic")["index_version"] == 2
    assert len(repo.get_index_entries("t-quadratic", 1)) == 7  # old retained for pinned readers
    assert len(repo.get_index_entries("t-quadratic", 2)) == 7


def test_resume_after_failure(repo):
    flaky = FlakyEmbedder(fail_on_call=2, dim=8)
    with pytest.raises(RuntimeError):
        asyncio.run(build_index(repo, flaky, "t-quadratic", batch=2))
    b = repo.get_active_build("t-quadratic")
    assert b["status"] == "failed" and b["index_version"] == 1
    partial = b["embedded_count"]
    assert 0 < partial < 7
    assert repo.get_ready_index("t-quadratic") is None  # not published on failure
    # resume reuses same version, skips already-embedded
    v = asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic", batch=2))
    assert v == 1
    b = repo.get_build("t-quadratic", 1)
    assert b["status"] == "ready" and b["embedded_count"] == 7
    assert repo.get_ready_index("t-quadratic")["index_version"] == 1
    assert len(repo.get_index_entries("t-quadratic", 1)) == 7


def test_deleted_doc_excluded_from_build(repo):
    doc = repo.list_documents("t-quadratic")[0]
    repo.tombstone_document(doc["id"])
    v = asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic"))
    assert repo.get_index_entries("t-quadratic", v) == []
    assert repo.get_build("t-quadratic", v)["total_count"] == 0
