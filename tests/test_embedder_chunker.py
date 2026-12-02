"""#19 EmbedderClient seam + versioned chunker (fake embedder, no API)."""
from __future__ import annotations

import asyncio

from agent.chunker import CHUNKER_VERSION, chunk_text
from agent.context import estimate_tokens
from agent.embedder import EMBEDDER_VERSION, FakeEmbedder


def test_fake_embedder_deterministic_and_batch_order():
    e = FakeEmbedder(dim=8)
    a, b = asyncio.run(e.embed(["hello", "world"]))
    a2 = asyncio.run(e.embed(["hello"]))[0]
    assert a == a2
    assert a != b
    assert len(a) == 8
    assert asyncio.run(e.embed([])) == []
    assert e.model and e.dim == 8
    assert EMBEDDER_VERSION == "emb-v1"


def test_chunker_short_single_chunk():
    cs = chunk_text("一元二次方程的一般形式为 ax²+bx+c=0。")
    assert len(cs) == 1
    assert cs[0].seq == 0 and cs[0].token_est > 0
    assert CHUNKER_VERSION == "chunk-v1"


def test_chunker_budget_and_overlap():
    para = "判别式决定实数根的情况。" * 6  # ~84 tokens each
    text = "\n\n".join(f"# 节{i}\n{para}" for i in range(6))
    cs = chunk_text(text, max_tokens=250, overlap=120)
    assert len(cs) > 1
    assert [c.seq for c in cs] == list(range(len(cs)))
    for c in cs:
        assert c.token_est <= 250 + 120  # budget + carried overlap
    # consecutive chunks share overlap text
    shared = sum(1 for x, y in zip(cs, cs[1:]) if x.text.split("\n\n")[-1] in y.text)
    assert shared >= 1
    assert any(c.meta.get("section") for c in cs)


def test_chunker_overlong_paragraph_hard_split():
    long = "特征值与特征向量是线性代数的核心概念。" * 60
    cs = chunk_text(long, max_tokens=100, overlap=0)
    assert len(cs) > 1
    assert all(c.token_est <= 100 for c in cs)
    assert "".join(c.text for c in cs).replace("\n\n", "") .startswith("特征值")


def test_chunker_pure_deterministic():
    t = "# A\n内容一。\n\n# B\n内容二。"
    assert [c.text for c in chunk_text(t)] == [c.text for c in chunk_text(t)]
