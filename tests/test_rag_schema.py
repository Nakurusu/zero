"""#18 RAG schema/repo invariants. Storage only — NO search/scoring asserted here."""
from __future__ import annotations

import math
import sqlite3

import pytest

from agent.storage import Repo, load_seed
from agent.storage.repo import pack_vector, unpack_vector


def test_seed_creates_documents_and_chunks_plus_legacy(repo):
    docs = repo.list_documents("t-quadratic")
    assert len(docs) == 1
    entries = repo.con.execute("SELECT COUNT(*) FROM chunks WHERE topic_id='t-quadratic'").fetchone()[0]
    assert entries == 7
    # single authority: chunks (legacy material_snippets removed at #22)
    cv = repo.latest_chunker_version("t-quadratic")
    assert len(repo.list_topic_chunks("t-quadratic", cv)) == 7


def test_seed_idempotent_for_rag(db_path):
    from tests.server import SEED_PATH
    repo = Repo(db_path)
    before = repo.con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    load_seed(repo, SEED_PATH, "agent-seed-v1")
    after = repo.con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert before == after == 7
    repo.close()


def test_chunk_uuid_pk_and_unique_version_seq(repo):
    doc = repo.list_documents("t-quadratic")[0]
    c = repo.add_chunk(doc["id"], "t-quadratic", 99, "text", "cv-test", "hash99")
    assert len(c["id"]) == 32  # uuid hex, not content hash
    with pytest.raises(sqlite3.IntegrityError):
        repo.add_chunk(doc["id"], "t-quadratic", 99, "other", "cv-test", "hashX")
    # different chunker_version same seq allowed (historical retention)
    c2 = repo.add_chunk(doc["id"], "t-quadratic", 99, "text-v2", "cv-test2", "hash99")
    assert c2["id"] != c["id"]


def test_embedding_dim_reject_and_l2_normalize(repo):
    doc = repo.list_documents("t-quadratic")[0]
    c = repo.add_chunk(doc["id"], "t-quadratic", 98, "t", "cv-e", "h98")
    with pytest.raises(ValueError):
        repo.add_embedding(c["id"], "ev1", "m", 4, [1.0, 2.0, 3.0])  # dim mismatch
    assert repo.add_embedding(c["id"], "ev1", "m", 4, [3.0, 4.0, 0.0, 0.0])
    vec = repo.get_embedding(c["id"], "ev1")
    assert abs(math.sqrt(sum(x * x for x in vec)) - 1.0) < 1e-6
    assert abs(vec[0] - 0.6) < 1e-6 and abs(vec[1] - 0.8) < 1e-6
    blob = repo.con.execute("SELECT vector FROM embeddings WHERE chunk_id=?", (c["id"],)).fetchone()[0]
    assert unpack_vector(blob, 4) == vec


def test_publish_index_atomic_entries_and_versions(repo):
    doc = repo.list_documents("t-quadratic")[0]
    ids = [r["id"] for r in repo.con.execute("SELECT id FROM chunks WHERE document_id=? LIMIT 3", (doc["id"],)).fetchall()]
    assert repo.publish_index("t-quadratic", 1, "preset-v1", "ev1", "m", 4, ids)
    ready = repo.get_ready_index("t-quadratic")
    assert ready["index_version"] == 1
    assert sorted(repo.get_index_entries("t-quadratic", 1)) == sorted(ids)
    # new version retains old
    assert repo.publish_index("t-quadratic", 2, "preset-v1", "ev1", "m", 4, ids[:2])
    assert repo.get_ready_index("t-quadratic")["index_version"] == 2
    assert len(repo.get_index_entries("t-quadratic", 1)) == 3  # old retained
    assert len(repo.get_index_entries("t-quadratic", 2)) == 2


def test_purge_document_derived(repo):
    doc = repo.list_documents("t-quadratic")[0]
    ids = [r["id"] for r in repo.con.execute("SELECT id FROM chunks WHERE document_id=?", (doc["id"],)).fetchall()]
    repo.publish_index("t-quadratic", 1, "preset-v1", "ev1", "m", 4, ids)
    for cid in ids:
        repo.add_embedding(cid, "ev1", "m", 4, [1.0, 0, 0, 0])
    counts = repo.purge_document_derived(doc["id"])
    assert counts["chunks"] == 7 and counts["embeddings"] == 7 and counts["entries"] == 7
    assert repo.get_chunks_by_ids(ids) == []
    assert repo.get_index_entries("t-quadratic", 1) == []


def test_repo_has_no_search_or_scoring(repo):
    for name in ("search", "retrieve", "query_chunks", "rank", "score"):
        assert not hasattr(repo, name), f"#18 boundary violated: repo.{name}"


def test_pack_vector_dim_and_endian():
    blob = pack_vector([1.0, 0.0], 2)
    assert len(blob) == 8  # float32 * 2
    assert unpack_vector(blob, 2) == [1.0, 0.0]
    with pytest.raises(ValueError):
        pack_vector([1.0], 2)
