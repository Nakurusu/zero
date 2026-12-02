"""#24 eval snapshot: both runs share ONE built index (same index_version, no re-embed)."""
from __future__ import annotations

import asyncio
import json
import shutil

from agent.embedder import FakeEmbedder
from agent.retriever import Retriever
from agent.storage import Repo
from eval.harness import build_snapshot
from tests.server import SEED_PATH

CASES = SEED_PATH.parent.parent / "eval" / "cases.json"


def test_snapshot_two_runs_same_index(tmp_path):
    snap = build_snapshot(SEED_PATH, CASES, tmp_path / "snap.db", FakeEmbedder(dim=8))
    versions = []
    for name in ("run1.db", "run2.db"):
        dst = tmp_path / name
        shutil.copyfile(snap, dst)
        repo = Repo(dst)
        idx = repo.get_ready_index("t-quadratic")
        versions.append((idx["index_version"], idx["chunker_version"], idx["embedder_version"]))
        repo.create_eval_run(name, repo.get_meta("seed_manifest_hash"), "m", {}, {}, "1",
                             idx["index_version"], idx["chunker_version"], idx["embedder_version"])
        row = repo.get_eval_run(name)
        assert row["index_version"] == idx["index_version"]
        repo.close()
    assert versions[0] == versions[1] == (1, "preset-v1", "emb-v1")
    # identical embeddings (no re-embed drift)
    r1, r2 = Repo(tmp_path / "run1.db"), Repo(tmp_path / "run2.db")
    cid = r1.get_index_entries("t-quadratic", 1)[0]
    assert r1.get_embedding(cid, "emb-v1") == r2.get_embedding(cid, "emb-v1")
    r1.close()
    r2.close()


def test_recall_probe_on_snapshot(tmp_path):
    snap = build_snapshot(SEED_PATH, CASES, tmp_path / "snap.db", FakeEmbedder(dim=8))
    repo = Repo(snap)
    gold = json.loads((SEED_PATH.parent.parent / "eval" / "checks.json").read_text())["retrieval_gold"]
    retr = Retriever(repo, FakeEmbedder(dim=8), top_k=5)
    hitn = 0
    for g in gold:
        hits = asyncio.run(retr.retrieve("t-quadratic", g["query"], top_k=5))
        titles = [json.loads(c["meta"]).get("title") for c in repo.get_chunks_by_ids([h.chunk_id for h in hits])]
        if g["gold_title"] in titles:
            hitn += 1
    assert hitn == len(gold)  # keyword signal guarantees gold in top-5 on preset
    repo.close()


def test_no_index_means_not_ready(tmp_path):
    repo = Repo(tmp_path / "empty.db")
    from agent.storage import load_seed
    load_seed(repo, SEED_PATH, "agent-seed-v1")
    assert repo.get_ready_index("t-quadratic") is None  # run_eval would refuse (force ready)
    repo.close()
