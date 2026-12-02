"""Build the shared eval index snapshot ONCE (real embedder); both runs copy it.

Usage: python scripts/make_eval_snapshot.py [--out eval/snapshot.db]
Then:  python eval/harness.py --snapshot eval/snapshot.db   (run 1)
       python eval/harness.py --snapshot eval/snapshot.db   (run 2)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from agent.config import Settings
from agent.embedder import OpenAICompatEmbedder
from agent.storage import Repo
from eval.harness import build_snapshot


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "eval" / "snapshot.db"))
    parser.add_argument("--seed", default=str(ROOT / "seeds" / "seed.json"))
    parser.add_argument("--cases", default=str(ROOT / "eval" / "cases.json"))
    args = parser.parse_args()
    settings = Settings.from_env()
    assert settings.api_key, "API_KEY missing (.env)"
    emb = OpenAICompatEmbedder(settings)
    out = build_snapshot(Path(args.seed), Path(args.cases), Path(args.out), emb, settings.seed_hmac_key)
    repo = Repo(out)
    for (tid,) in repo.con.execute("SELECT id FROM topics").fetchall():
        idx = repo.get_ready_index(tid)
        print(f"topic={tid} index_version={idx['index_version']} "
              f"chunker={idx['chunker_version']} embedder={idx['embedder_version']} dim={idx['dim']}")
    repo.close()
    print(f"snapshot: {out}")


if __name__ == "__main__":
    main()
