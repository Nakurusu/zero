"""#23 erasure purge + delete propagation (purge derived, rebuild excludes, refs resolve empty)."""
from __future__ import annotations

import asyncio

from agent.embedder import FakeEmbedder
from agent.erasure import delete_document, delete_topic
from agent.indexer import build_index
from agent.retriever import Retriever


def _built(repo):
    asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic"))


def test_delete_document_purges_and_rebuild_excludes(repo):
    _built(repo)
    doc = repo.list_documents("t-quadratic")[0]
    old_ids = repo.get_index_entries("t-quadratic", 1)
    counts = asyncio.run(delete_document(repo, doc["id"], FakeEmbedder(dim=8)))
    assert counts == {"chunks": 7, "embeddings": 7, "entries": 7}
    assert repo.get_document(doc["id"])["deleted_at"] is not None
    assert repo.get_chunks_by_ids(old_ids) == []          # historical refs resolve empty
    assert repo.get_ready_index("t-quadratic")["index_version"] == 2
    assert repo.get_index_entries("t-quadratic", 2) == []  # new version excludes deleted
    r = Retriever(repo, FakeEmbedder(dim=8))
    assert asyncio.run(r.retrieve("t-quadratic", "韦达定理")) == []


def test_partial_delete_keeps_other_doc(repo):
    _built(repo)
    doc2 = repo.create_document("t-quadratic", "补充材料", "h2")
    c2 = repo.add_chunk(doc2["id"], "t-quadratic", 0, "补充：配方法完全平方。", "preset-v1", "h2c",
                        meta={"title": "补充", "keywords": ["配方"]})
    asyncio.run(build_index(repo, FakeEmbedder(dim=8), "t-quadratic"))  # v2 both docs
    assert len(repo.get_index_entries("t-quadratic", 2)) == 8
    doc1 = repo.list_documents("t-quadratic")[0]
    asyncio.run(delete_document(repo, doc1["id"], FakeEmbedder(dim=8)))  # v3
    entries = repo.get_index_entries("t-quadratic", 3)
    assert entries == [c2["id"]]
    assert repo.get_embedding(c2["id"], "emb-v1") is not None


def test_delete_topic_cancels_running_and_purges(repo):
    _built(repo)
    turn = repo.try_claim("c-demo", "问", "inst-A", "explain-first", 1)["turn"]
    totals = asyncio.run(delete_topic(repo, "t-quadratic", FakeEmbedder(dim=8)))
    assert totals["chunks"] == 7 and totals["embeddings"] == 7
    assert repo.get_turn(turn["id"])["cancel_requested"] == 1
    assert repo.list_documents("t-quadratic") == []
    assert repo.get_index_entries("t-quadratic", repo.get_ready_index("t-quadratic")["index_version"]) == []
