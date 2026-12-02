"""Versioned structure-aware chunker (D9.3). Pure: no IO/clock/random.

Paragraph/heading units packed to a token budget with tail overlap; over-long
paragraphs hard-split. chunker_version recorded per chunk; old versions retained
by storage for historical reference resolution.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .context import estimate_tokens

CHUNKER_VERSION = "chunk-v1"
DEFAULT_MAX_TOKENS = 512
DEFAULT_OVERLAP = 64


@dataclass
class ChunkSpec:
    seq: int
    text: str
    token_est: int
    meta: dict = field(default_factory=dict)


def _units(text: str) -> list[tuple[str, int, str | None]]:
    paras: list[tuple[str, str | None]] = []
    cur: list[str] = []
    heading: str | None = None
    for ln in text.split("\n"):
        if ln.strip().startswith("#"):
            heading = ln.strip().lstrip("#").strip()
        if not ln.strip():
            if cur:
                paras.append(("\n".join(cur), heading))
                cur = []
        else:
            cur.append(ln)
    if cur:
        paras.append(("\n".join(cur), heading))
    return [(p, estimate_tokens(p), h) for p, h in paras if p.strip()]


def _split_long(para: str, max_tokens: int) -> list[str]:
    out: list[str] = []
    rest = para
    while estimate_tokens(rest) > max_tokens:
        cut = len(rest)
        while cut > 0 and estimate_tokens(rest[:cut]) > max_tokens:
            idx = rest.rfind("。", 0, cut - 1)
            if idx <= 0:
                cut = max(1, len(rest) // 2)
                break
            cut = idx + 1
        out.append(rest[:cut])
        rest = rest[cut:]
    if rest.strip():
        out.append(rest)
    return out


def chunk_text(text: str, max_tokens: int = DEFAULT_MAX_TOKENS,
               overlap: int = DEFAULT_OVERLAP) -> list[ChunkSpec]:
    units = _units(text)
    chunks: list[ChunkSpec] = []
    cur: list[tuple[str, int, str | None]] = []
    cur_tok = 0

    def emit(units_: list[tuple[str, int, str | None]]) -> None:
        body = "\n\n".join(u[0] for u in units_)
        heading = next((u[2] for u in reversed(units_) if u[2]), None)
        chunks.append(ChunkSpec(seq=len(chunks), text=body,
                                token_est=estimate_tokens(body),
                                meta={"section": heading} if heading else {}))

    for p, t, h in units:
        if t > max_tokens:
            if cur:
                emit(cur)
                cur, cur_tok = [], 0
            for piece in _split_long(p, max_tokens):
                emit([(piece, estimate_tokens(piece), h)])
            continue
        if cur and cur_tok + t > max_tokens:
            emit(cur)
            carry: list[tuple[str, int, str | None]] = []
            ct = 0
            for u in reversed(cur):
                if ct + u[1] <= overlap:
                    carry.insert(0, u)
                    ct += u[1]
                else:
                    break
            cur, cur_tok = carry, ct
        cur.append((p, t, h))
        cur_tok += t
    if cur:
        emit(cur)
    return chunks
