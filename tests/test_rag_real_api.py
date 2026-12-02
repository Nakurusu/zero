"""#25 RAG real-API acceptance: retrieval-augmented turn, degrade path, two runs share snapshot index."""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from agent.config import Settings
from agent.embedder import OpenAICompatEmbedder
from agent.storage import Repo, load_seed
from eval.harness import build_snapshot, run_eval
from tests.server import SEED_PATH, Server, create_conversation, requires_api, run_stream

pytestmark = [requires_api, pytest.mark.real_api]

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "eval" / "cases.json"
CHECKS = ROOT / "eval" / "checks.json"


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    settings = Settings.from_env()
    emb = OpenAICompatEmbedder(settings)
    p = tmp_path_factory.mktemp("snap") / "snap.db"
    build_snapshot(SEED_PATH, CASES, p, emb, settings.seed_hmac_key)  # consumes+closes emb in-loop
    return p


def test_retrieval_augmented_turn(snapshot, tmp_path):
    db = tmp_path / "r.db"
    shutil.copyfile(snapshot, db)
    s = Server(db).start()
    try:
        cid = create_conversation(s.base_url, "explain-first", 1)
        evs, tid = run_stream(s.base_url, cid, "请讲解韦达定理并引用材料", "rag-real-1")
        assert evs[-1][0] == "done", evs[-1]
        repo = Repo(db)
        idx = repo.get_ready_index("t-quadratic")
        tc = repo.get_turn_context(tid)
        assert tc and all(repo.get_chunk(c["snippet_id"]) is not None for c in tc)
        ev = repo.con.execute(
            "SELECT index_version, degraded FROM retrieval_events WHERE turn_id=? AND source='preselect'",
            (tid,)).fetchone()
        assert ev["degraded"] == 0 and ev["index_version"] == idx["index_version"]
        repo.close()
    finally:
        s.stop()


def test_degrade_without_index_still_completes(tmp_path):
    db = tmp_path / "d.db"
    repo = Repo(db)
    load_seed(repo, SEED_PATH, "agent-seed-v1")
    repo.close()
    s = Server(db, extra_env={"AGENT_INDEX_BUILD_ON_STARTUP": "0"}).start()
    try:
        cid = create_conversation(s.base_url, "explain-first", 1)
        evs, tid = run_stream(s.base_url, cid, "请讲解韦达定理", "rag-degrade")
        assert evs[-1][0] == "done", evs[-1]
        repo = Repo(db)
        ev = repo.con.execute(
            "SELECT degraded FROM retrieval_events WHERE turn_id=? AND source='preselect'", (tid,)).fetchone()
        assert ev["degraded"] == 1
        repo.close()
    finally:
        s.stop()


def test_two_runs_share_snapshot_index(snapshot, tmp_path):
    out = tmp_path / "runs"
    s1 = run_eval(CASES, CHECKS, SEED_PATH, out, case_filter=["case-1"], snapshot=snapshot)
    s2 = run_eval(CASES, CHECKS, SEED_PATH, out, case_filter=["case-1"], snapshot=snapshot)
    assert s1["run_id"] != s2["run_id"]
    assert s1["index_version"] == s2["index_version"]
    assert s1["chunker_version"] == s2["chunker_version"]
    assert s1["embedder_version"] == s2["embedder_version"]
    assert s1["recall_at_k"] == s2["recall_at_k"]  # same snapshot => deterministic probe
    for s in (s1, s2):
        for arm in s["strategies"].values():
            rh = arm["checks"]["retrieval_hit"]
            assert rh["passed"] == rh["total"]
