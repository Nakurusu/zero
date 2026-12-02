"""Resumable index build + atomic version publish (D9.3 / #20).

embed_status + progress in index_builds; already-embedded chunks skipped on
resume (content-addressed idempotence); publish_index swaps index_meta +
index_entries in one transaction; old versions retained for pinned readers.
"""
from __future__ import annotations

import asyncio
import threading

from .chunker import CHUNKER_VERSION
from .embedder import EMBEDDER_VERSION, EmbedderClient
from .storage.repo import Repo


async def build_index(repo: Repo, embedder: EmbedderClient, topic_id: str,
                      chunker_version: str | None = None, batch: int = 16) -> int:
    active = repo.get_active_build(topic_id)
    if active:
        version = active["index_version"]
        cv, ev = active["chunker_version"], active["embedder_version"]
        model, dim = active["model"], active["dim"]
    else:
        version = repo.next_index_version(topic_id)
        cv = chunker_version or repo.latest_chunker_version(topic_id) or CHUNKER_VERSION
        ev = EMBEDDER_VERSION
        model, dim = embedder.model, embedder.dim
        repo.create_build(topic_id, version, cv, ev, model, dim, 0)

    chunks = repo.list_topic_chunks(topic_id, cv)
    ids = [c["id"] for c in chunks]
    repo.update_build(topic_id, version, status="embedding", total_count=len(chunks))
    try:
        while True:
            pending = [c for c in chunks if repo.get_embedding(c["id"], ev) is None]
            if not pending:
                break
            for i in range(0, len(pending), batch):
                grp = pending[i:i + batch]
                vecs = await embedder.embed([c["text"] for c in grp])
                for c, v in zip(grp, vecs):
                    repo.add_embedding(c["id"], ev, model, dim, v)
                done = sum(1 for c in chunks if repo.get_embedding(c["id"], ev) is not None)
                repo.update_build(topic_id, version, embedded_count=done)
    except Exception:
        repo.update_build(topic_id, version, status="failed")
        raise

    if any(repo.get_embedding(c["id"], ev) is None for c in chunks):
        repo.update_build(topic_id, version, status="failed")
        raise RuntimeError("incomplete embeddings after build")

    repo.publish_index(topic_id, version, cv, ev, model, dim, ids)
    repo.update_build(topic_id, version, status="ready", embedded_count=len(chunks))
    return version


def start_build_thread(db_path, embedder_factory, topic_id: str, **kw) -> threading.Thread:
    """Run a build off the server event-loop on a dedicated thread + connection."""
    def run() -> None:
        repo = Repo(db_path)
        try:
            asyncio.run(build_index(repo, embedder_factory(), topic_id, **kw))
        finally:
            repo.close()
    t = threading.Thread(target=run, daemon=True, name="index-build")
    t.start()
    return t
