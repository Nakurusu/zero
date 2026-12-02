"""Erasure + delete propagation (D4 / D9.5 / #23).

Delete = tombstone original + PURGE derived (all chunker versions of chunks /
embeddings / index_entries) + trigger rebuild so a new index_version excludes
the deleted chunks (old index never points at purged content). Vectors are
purged, not tombstoned: they can be inverted to recover content.
In-flight turns' historical refs resolve to empty (graceful), never resurrect.
"""
from __future__ import annotations

from .embedder import EmbedderClient
from .indexer import build_index
from .storage.repo import Repo


async def delete_document(repo: Repo, doc_id: str, embedder: EmbedderClient | None = None) -> dict:
    doc = repo.get_document(doc_id)
    if doc is None:
        return {"chunks": 0, "embeddings": 0, "entries": 0}
    topic = doc["topic_id"]
    repo.tombstone_document(doc_id)
    counts = repo.purge_document_derived(doc_id)
    if embedder is not None:
        await build_index(repo, embedder, topic)  # new version without deleted chunks
    return counts


async def delete_topic(repo: Repo, topic_id: str, embedder: EmbedderClient | None = None) -> dict:
    # cancel in-flight turns of this topic's conversations first
    repo.con.execute(
        "UPDATE turns SET cancel_requested=1 WHERE status='running' AND conversation_id IN "
        "(SELECT id FROM conversations WHERE topic_id=?)", (topic_id,),
    )
    totals = {"chunks": 0, "embeddings": 0, "entries": 0}
    for doc in repo.list_documents(topic_id):
        c = await delete_document(repo, doc["id"], embedder=None)
        for k in totals:
            totals[k] += c[k]
    if embedder is not None:
        await build_index(repo, embedder, topic_id)
    return totals
