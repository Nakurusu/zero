from __future__ import annotations

import functools
import json
import math
import sqlite3
import struct
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = Path(__file__).with_name("schema.sql")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id() -> str:
    return uuid.uuid4().hex


def _row(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


class DbBusyError(Exception):
    """SQLite write-lock contention persisted after retries (peak load)."""


def pack_vector(vec: list[float], dim: int) -> bytes:
    """float32 little-endian, L2-normalized (cosine -> dot product). Dim mismatch rejected."""
    if len(vec) != dim:
        raise ValueError(f"vector dim {len(vec)} != expected {dim}")
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return struct.pack(f"<{dim}f", *[x / norm for x in vec])


def unpack_vector(blob: bytes, dim: int) -> list[float]:
    return list(struct.unpack(f"<{dim}f", blob))


_LOCK_BACKOFF = (0.05, 0.1, 0.2)


def _locked_retry(method):
    """Retry write-lock contention with backoff; raise DbBusyError when exhausted."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        for attempt in range(3):
            try:
                return method(self, *args, **kwargs)
            except sqlite3.OperationalError:
                if self.con.in_transaction:
                    self.con.execute("ROLLBACK")
                if attempt == 2:
                    raise DbBusyError(f"{method.__name__}: database locked after retries") from None
                time.sleep(_LOCK_BACKOFF[attempt])
    return wrapper


class Repo:
    """SQLite(WAL) implementation of the storage seam.

    All executor writes are fenced: they only land while the turn is still
    running under the same owner_instance and fence_token captured at claim.
    Recovery bumps fence_token, so a stale owner's writes match zero rows.
    """

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(self.db_path, timeout=0.3, isolation_level=None, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA busy_timeout=300")
        self.con.execute("PRAGMA foreign_keys=ON")
        self.init_schema()

    def close(self) -> None:
        self.con.close()

    def init_schema(self) -> None:
        self.con.executescript(_SCHEMA.read_text(encoding="utf-8"))
        self.con.execute(
            "INSERT OR IGNORE INTO metadata(key, value) VALUES('schema_version', '1')"
        )
        for col, decl in (("index_version", "INTEGER"), ("chunker_version", "TEXT"), ("embedder_version", "TEXT")):
            try:
                self.con.execute(f"ALTER TABLE eval_runs ADD COLUMN {col} {decl}")
            except sqlite3.OperationalError:
                pass  # column already exists

    # ---------- metadata / seed ----------

    def get_meta(self, key: str) -> str | None:
        row = self.con.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.con.execute(
            "INSERT INTO metadata(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # ---------- conversations / preset data ----------

    def create_conversation(
        self, topic_id: str, user_id: str, strategy_name: str, strategy_version: int,
        conv_id: str | None = None,
    ) -> dict:
        conv_id = conv_id or new_id()
        self.con.execute(
            "INSERT INTO conversations(id, topic_id, user_id, strategy_name, strategy_version, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (conv_id, topic_id, user_id, strategy_name, strategy_version, now_iso()),
        )
        return self.get_conversation(conv_id)

    def get_conversation(self, conv_id: str) -> dict | None:
        return _row(self.con.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone())

    def set_conversation_strategy(self, conv_id: str, name: str, version: int) -> bool:
        cur = self.con.execute(
            "UPDATE conversations SET strategy_name=?, strategy_version=? WHERE id=?",
            (name, version, conv_id),
        )
        return cur.rowcount > 0

    def get_questions(self, topic_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM questions WHERE topic_id=? ORDER BY id", (topic_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_question(self, question_id: str) -> dict | None:
        return _row(self.con.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone())

    def get_learning_state(self, user_id: str, topic_id: str) -> dict | None:
        return _row(self.con.execute(
            "SELECT * FROM learning_state WHERE user_id=? AND topic_id=?", (user_id, topic_id)
        ).fetchone())

    # ---------- claim / turn lifecycle ----------

    def try_claim(
        self,
        conv_id: str,
        content: str,
        owner_instance: str,
        planned_strategy: str,
        planned_version: int,
        client_msg_id: str | None = None,
        parent_turn_id: str | None = None,
        eval_run_id: str | None = None,
        case_id: str | None = None,
        turn_index: int | None = None,
    ) -> dict:
        """One atomic claim attempt. Returns kind: claimed | exists | busy."""
        try:
            self.con.execute("BEGIN IMMEDIATE")
            if client_msg_id is not None:
                row = self.con.execute(
                    "SELECT * FROM turns WHERE conversation_id=? AND client_msg_id=?",
                    (conv_id, client_msg_id),
                ).fetchone()
                if row:
                    self.con.execute("COMMIT")
                    return {"kind": "exists", "turn": dict(row)}
            if self.con.execute(
                "SELECT 1 FROM turns WHERE conversation_id=? AND status='running'", (conv_id,)
            ).fetchone():
                self.con.execute("COMMIT")
                return {"kind": "busy"}
            seq = self.con.execute(
                "SELECT COALESCE(MAX(turn_seq), 0) + 1 FROM turns WHERE conversation_id=?",
                (conv_id,),
            ).fetchone()[0]
            turn_id = new_id()
            ts = now_iso()
            self.con.execute(
                "INSERT INTO turns(id, conversation_id, turn_seq, status, planned_strategy, planned_version, "
                "owner_instance, fence_token, client_msg_id, parent_turn_id, eval_run_id, case_id, turn_index, started_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (turn_id, conv_id, seq, "running", planned_strategy, planned_version,
                 owner_instance, 0, client_msg_id, parent_turn_id, eval_run_id, case_id, turn_index, ts),
            )
            self.con.execute(
                "INSERT INTO messages(id, conversation_id, turn_id, role, content, msg_seq, is_partial, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (new_id(), conv_id, turn_id, "user", content, 2 * seq - 1, 0, ts),
            )
            self.con.execute(
                "INSERT INTO messages(id, conversation_id, turn_id, role, content, msg_seq, is_partial, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (new_id(), conv_id, turn_id, "assistant", "", 2 * seq, 1, ts),
            )
            self.con.execute("COMMIT")
            return {"kind": "claimed", "turn": self.get_turn(turn_id)}
        except sqlite3.IntegrityError as exc:
            self.con.execute("ROLLBACK")
            msg = str(exc)
            if "client_msg_id" in msg:
                row = self.con.execute(
                    "SELECT * FROM turns WHERE conversation_id=? AND client_msg_id=?",
                    (conv_id, client_msg_id),
                ).fetchone()
                return {"kind": "exists", "turn": dict(row)}
            # Partial unique index reports the column name, not the index name.
            if "turns.conversation_id" in msg:
                return {"kind": "busy"}
            raise
        except sqlite3.OperationalError:
            # Write-lock contention under peak: treat as busy so the slot waits,
            # instead of surfacing a 500.
            if self.con.in_transaction:
                self.con.execute("ROLLBACK")
            return {"kind": "busy"}

    def get_turn(self, turn_id: str) -> dict | None:
        return _row(self.con.execute("SELECT * FROM turns WHERE id=?", (turn_id,)).fetchone())

    def list_turns(self, conv_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT t.*, "
            "(SELECT COALESCE(SUM(input_tokens),0) FROM model_calls WHERE turn_id=t.id) AS input_tokens, "
            "(SELECT COALESCE(SUM(output_tokens),0) FROM model_calls WHERE turn_id=t.id) AS output_tokens, "
            "(SELECT COUNT(*) FROM tool_calls WHERE turn_id=t.id) AS tool_count "
            "FROM turns t WHERE t.conversation_id=? ORDER BY t.turn_seq",
            (conv_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_messages(self, conv_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM messages WHERE conversation_id=? ORDER BY msg_seq", (conv_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def turn_messages(self, turn_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM messages WHERE turn_id=? ORDER BY msg_seq", (turn_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def history_turns(self, conv_id: str) -> list[dict]:
        """Completed turns with their message pairs, oldest first (context candidates)."""
        turns = self.con.execute(
            "SELECT * FROM turns WHERE conversation_id=? AND status='completed' ORDER BY turn_seq",
            (conv_id,),
        ).fetchall()
        out = []
        for t in turns:
            msgs = self.turn_messages(t["id"])
            out.append({"turn": dict(t), "messages": msgs})
        return out

    # ---------- fenced writes (executor) ----------

    def _owns(self, turn_id: str, owner: str, fence: int) -> bool:
        row = self.con.execute(
            "SELECT 1 FROM turns WHERE id=? AND status='running' AND owner_instance=? AND fence_token=?",
            (turn_id, owner, fence),
        ).fetchone()
        return row is not None

    @_locked_retry
    def write_plan(
        self, turn_id: str, owner: str, fence: int, *,
        actual_strategy: str, actual_version: int, fallback_reason: str | None,
        plan_doc: dict, plan_schema_version: int, context_builder_version: str,
        preselected_snippets: list[str],
    ) -> bool:
        self.con.execute("BEGIN IMMEDIATE")
        cur = self.con.execute(
            "UPDATE turns SET actual_strategy=?, actual_version=?, fallback_reason=?, "
            "plan_schema_version=?, context_builder_version=?, plan_doc=? "
            "WHERE id=? AND status='running' AND owner_instance=? AND fence_token=?",
            (actual_strategy, actual_version, fallback_reason, plan_schema_version,
             context_builder_version, json.dumps(plan_doc, ensure_ascii=False),
             turn_id, owner, fence),
        )
        if cur.rowcount == 0:
            self.con.execute("ROLLBACK")
            return False
        for sid in preselected_snippets:
            self.con.execute(
                "INSERT OR IGNORE INTO turn_context(turn_id, snippet_id, source) VALUES(?,?, 'preselected')",
                (turn_id, sid),
            )
        self.con.execute("COMMIT")
        return True

    @_locked_retry
    def flush_partial(self, turn_id: str, owner: str, fence: int, content: str) -> bool:
        cur = self.con.execute(
            "UPDATE messages SET content=?, is_partial=1 "
            "WHERE turn_id=? AND role='assistant' AND EXISTS ("
            "SELECT 1 FROM turns WHERE id=messages.turn_id AND status='running' "
            "AND owner_instance=? AND fence_token=?)",
            (content, turn_id, owner, fence),
        )
        return cur.rowcount > 0

    @_locked_retry
    def append_model_call(
        self, turn_id: str, owner: str, fence: int, *, call_seq: int, model_id: str,
        params: dict, input_tokens: int | None, output_tokens: int | None, latency_ms: int,
    ) -> bool:
        cur = self.con.execute(
            "INSERT INTO model_calls(turn_id, call_seq, model_id, params, input_tokens, output_tokens, latency_ms, created_at) "
            "SELECT ?,?,?,?,?,?,?,? WHERE EXISTS ("
            "SELECT 1 FROM turns WHERE id=? AND status='running' AND owner_instance=? AND fence_token=?)",
            (turn_id, call_seq, model_id, json.dumps(params, ensure_ascii=False),
             input_tokens, output_tokens, latency_ms, now_iso(), turn_id, owner, fence),
        )
        return cur.rowcount > 0

    @_locked_retry
    def append_tool_call(
        self, turn_id: str, owner: str, fence: int, *, call_seq: int, tool_name: str,
        args: dict, result_ref: Any, latency_ms: int, was_allowed: bool,
    ) -> bool:
        cur = self.con.execute(
            "INSERT INTO tool_calls(turn_id, call_seq, tool_name, args, result_ref, latency_ms, was_allowed, created_at) "
            "SELECT ?,?,?,?,?,?,?,? WHERE EXISTS ("
            "SELECT 1 FROM turns WHERE id=? AND status='running' AND owner_instance=? AND fence_token=?)",
            (turn_id, call_seq, tool_name, json.dumps(args, ensure_ascii=False),
             json.dumps(result_ref, ensure_ascii=False), latency_ms, int(was_allowed), now_iso(),
             turn_id, owner, fence),
        )
        return cur.rowcount > 0

    @_locked_retry
    def add_context_snippets(self, turn_id: str, owner: str, fence: int, snippet_ids: list[str]) -> bool:
        if not self._owns(turn_id, owner, fence):
            return False
        for sid in snippet_ids:
            self.con.execute(
                "INSERT OR IGNORE INTO turn_context(turn_id, snippet_id, source) VALUES(?,?, 'tool')",
                (turn_id, sid),
            )
        return True

    @_locked_retry
    def append_answer_event(
        self, turn_id: str, owner: str, fence: int, *, user_id: str, topic_id: str,
        conv_id: str, question_id: str, user_answer: str, expected: str, correct: bool,
    ) -> bool:
        cur = self.con.execute(
            "INSERT INTO answer_events(user_id, topic_id, conversation_id, turn_id, question_id, "
            "user_answer, expected, correct, created_at) "
            "SELECT ?,?,?,?,?,?,?,?,? WHERE EXISTS ("
            "SELECT 1 FROM turns WHERE id=? AND status='running' AND owner_instance=? AND fence_token=?)",
            (user_id, topic_id, conv_id, turn_id, question_id, user_answer, expected,
             int(correct), now_iso(), turn_id, owner, fence),
        )
        return cur.rowcount > 0

    @_locked_retry
    def finalize_turn(
        self, turn_id: str, owner: str, fence: int, *, status: str,
        content: str | None = None, error_code: str | None = None, interrupt_reason: str | None = None,
        fallback_reason: str | None = None,
    ) -> bool:
        assert status in ("completed", "failed", "interrupted")
        self.con.execute("BEGIN IMMEDIATE")
        cur = self.con.execute(
            "UPDATE turns SET status=?, finished_at=?, error_code=?, interrupt_reason=?, "
            "fallback_reason=COALESCE(?, fallback_reason) "
            "WHERE id=? AND status='running' AND owner_instance=? AND fence_token=?",
            (status, now_iso(), error_code, interrupt_reason, fallback_reason, turn_id, owner, fence),
        )
        if cur.rowcount == 0:
            self.con.execute("ROLLBACK")
            return False
        if status == "completed":
            self.con.execute(
                "UPDATE messages SET content=?, is_partial=0 WHERE turn_id=? AND role='assistant'",
                (content or "", turn_id),
            )
        self.con.execute("COMMIT")
        return True

    def request_cancel(self, turn_id: str) -> dict | None:
        self.con.execute(
            "UPDATE turns SET cancel_requested=1 WHERE id=? AND status='running'", (turn_id,)
        )
        return self.get_turn(turn_id)

    def cancel_requested(self, turn_id: str) -> bool:
        row = self.con.execute(
            "SELECT cancel_requested FROM turns WHERE id=?", (turn_id,)
        ).fetchone()
        return bool(row and row["cancel_requested"])

    def turn_control(self, turn_id: str) -> dict | None:
        """One cheap read for the executor's between-chunk ownership/cancel poll."""
        return _row(self.con.execute(
            "SELECT status, cancel_requested, owner_instance, fence_token FROM turns WHERE id=?",
            (turn_id,),
        ).fetchone())

    # ---------- liveness / recovery ----------

    def heartbeat(self, instance_uuid: str) -> None:
        self.con.execute(
            "INSERT INTO worker_liveness(instance_uuid, last_heartbeat) VALUES(?, ?) "
            "ON CONFLICT(instance_uuid) DO UPDATE SET last_heartbeat=excluded.last_heartbeat",
            (instance_uuid, now_iso()),
        )

    @_locked_retry
    def reclaim_stale(self, ttl_seconds: float, reason: str = "process_restart") -> list[str]:
        cutoff = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() - ttl_seconds, tz=timezone.utc
        ).isoformat(timespec="milliseconds")
        self.con.execute("BEGIN IMMEDIATE")
        rows = self.con.execute(
            "SELECT id FROM turns WHERE status='running' AND (owner_instance IS NULL OR owner_instance NOT IN "
            "(SELECT instance_uuid FROM worker_liveness WHERE last_heartbeat >= ?))",
            (cutoff,),
        ).fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            self.con.execute(
                "UPDATE turns SET status='interrupted', interrupt_reason=?, finished_at=?, "
                "fence_token=fence_token+1 "
                "WHERE status='running' AND (owner_instance IS NULL OR owner_instance NOT IN "
                "(SELECT instance_uuid FROM worker_liveness WHERE last_heartbeat >= ?))",
                (reason, now_iso(), cutoff),
            )
        self.con.execute("COMMIT")
        return ids

    def list_running(self) -> list[dict]:
        rows = self.con.execute("SELECT * FROM turns WHERE status='running'").fetchall()
        return [dict(r) for r in rows]

    # ---------- audit reads / eval ----------

    def get_model_calls(self, turn_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM model_calls WHERE turn_id=? ORDER BY call_seq", (turn_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_tool_calls(self, turn_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM tool_calls WHERE turn_id=? ORDER BY call_seq", (turn_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_turn_context(self, turn_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM turn_context WHERE turn_id=? ORDER BY snippet_id", (turn_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def create_eval_run(
        self, run_id: str, seed_manifest_hash: str, model_id: str, params: dict,
        strategy_versions: dict, checks_version: str,
        index_version: int | None = None, chunker_version: str | None = None,
        embedder_version: str | None = None,
    ) -> None:
        self.con.execute(
            "INSERT INTO eval_runs(run_id, seed_manifest_hash, model_id, params, strategy_versions, checks_version, "
            "index_version, chunker_version, embedder_version, started_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (run_id, seed_manifest_hash, model_id, json.dumps(params, ensure_ascii=False),
             json.dumps(strategy_versions, ensure_ascii=False), checks_version,
             index_version, chunker_version, embedder_version, now_iso()),
        )

    def finish_eval_run(self, run_id: str) -> None:
        self.con.execute(
            "UPDATE eval_runs SET finished_at=? WHERE run_id=?", (now_iso(), run_id)
        )

    def get_eval_run(self, run_id: str) -> dict | None:
        return _row(self.con.execute("SELECT * FROM eval_runs WHERE run_id=?", (run_id,)).fetchone())

    def turns_for_run(self, run_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM turns WHERE eval_run_id=? ORDER BY case_id, turn_index", (run_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def insert_check_results(self, rows: list[dict]) -> None:
        self.con.executemany(
            "INSERT INTO eval_check_results(run_id, case_id, turn_index, strategy, check_name, passed, detail) "
            "VALUES(:run_id, :case_id, :turn_index, :strategy, :check_name, :passed, :detail)",
            rows,
        )

    def check_results_for_run(self, run_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM eval_check_results WHERE run_id=? ORDER BY case_id, turn_index, check_name",
            (run_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------- RAG storage (D9): CRUD / atomic publish / purge only. NO search/scoring here. ----------

    def create_document(self, topic_id: str, title: str, content_hash: str,
                        source_uri: str | None = None, mime: str | None = None,
                        page_count: int | None = None, doc_id: str | None = None) -> dict:
        doc_id = doc_id or new_id()
        self.con.execute(
            "INSERT OR IGNORE INTO documents(id, topic_id, title, source_uri, content_hash, mime, page_count, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (doc_id, topic_id, title, source_uri, content_hash, mime, page_count, "active", now_iso()),
        )
        return self.get_document(doc_id)

    def get_document(self, doc_id: str) -> dict | None:
        return _row(self.con.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone())

    def list_documents(self, topic_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM documents WHERE topic_id=? AND deleted_at IS NULL ORDER BY created_at", (topic_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def tombstone_document(self, doc_id: str) -> bool:
        cur = self.con.execute(
            "UPDATE documents SET deleted_at=?, status='deleted' WHERE id=? AND deleted_at IS NULL",
            (now_iso(), doc_id),
        )
        return cur.rowcount > 0

    def add_chunk(self, document_id: str, topic_id: str, seq: int, text: str,
                  chunker_version: str, content_hash: str, meta: dict | None = None,
                  token_est: int | None = None, chunk_id: str | None = None) -> dict:
        chunk_id = chunk_id or new_id()
        self.con.execute(
            "INSERT INTO chunks(id, document_id, topic_id, seq, text, token_est, meta, chunker_version, content_hash, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (chunk_id, document_id, topic_id, seq, text, token_est,
             json.dumps(meta or {}, ensure_ascii=False), chunker_version, content_hash, now_iso()),
        )
        return self.get_chunk(chunk_id)

    def get_chunk(self, chunk_id: str) -> dict | None:
        return _row(self.con.execute("SELECT * FROM chunks WHERE id=?", (chunk_id,)).fetchone())

    def get_chunks_by_ids(self, chunk_ids: list[str]) -> list[dict]:
        if not chunk_ids:
            return []
        ph = ",".join("?" * len(chunk_ids))
        rows = self.con.execute(f"SELECT * FROM chunks WHERE id IN ({ph})", chunk_ids).fetchall()
        return [dict(r) for r in rows]

    def add_embedding(self, chunk_id: str, embedder_version: str, model: str,
                      dim: int, vector: list[float]) -> bool:
        blob = pack_vector(vector, dim)  # raises on dim mismatch; L2-normalizes
        cur = self.con.execute(
            "INSERT OR IGNORE INTO embeddings(chunk_id, embedder_version, model, dim, vector, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (chunk_id, embedder_version, model, dim, blob, now_iso()),
        )
        return cur.rowcount > 0

    def get_embedding(self, chunk_id: str, embedder_version: str) -> list[float] | None:
        row = self.con.execute(
            "SELECT vector, dim FROM embeddings WHERE chunk_id=? AND embedder_version=?",
            (chunk_id, embedder_version),
        ).fetchone()
        return unpack_vector(row["vector"], row["dim"]) if row else None

    @_locked_retry
    def publish_index(self, topic_id: str, index_version: int, chunker_version: str,
                      embedder_version: str, model: str, dim: int, chunk_ids: list[str]) -> bool:
        """Atomic version publish: index_meta + index_entries in one transaction."""
        self.con.execute("BEGIN IMMEDIATE")
        self.con.execute(
            "INSERT OR REPLACE INTO index_meta(topic_id, index_version, chunker_version, embedder_version, model, dim, status, built_at) "
            "VALUES(?,?,?,?,?,?, 'ready', ?)",
            (topic_id, index_version, chunker_version, embedder_version, model, dim, now_iso()),
        )
        for cid in chunk_ids:
            self.con.execute(
                "INSERT OR IGNORE INTO index_entries(topic_id, index_version, chunk_id) VALUES(?,?,?)",
                (topic_id, index_version, cid),
            )
        self.con.execute("COMMIT")
        return True

    def get_ready_index(self, topic_id: str) -> dict | None:
        return _row(self.con.execute(
            "SELECT * FROM index_meta WHERE topic_id=? AND status='ready' ORDER BY index_version DESC LIMIT 1",
            (topic_id,),
        ).fetchone())

    def get_index(self, topic_id: str, index_version: int) -> dict | None:
        return _row(self.con.execute(
            "SELECT * FROM index_meta WHERE topic_id=? AND index_version=?", (topic_id, index_version)
        ).fetchone())

    def get_index_entries(self, topic_id: str, index_version: int) -> list[str]:
        rows = self.con.execute(
            "SELECT chunk_id FROM index_entries WHERE topic_id=? AND index_version=? ORDER BY chunk_id",
            (topic_id, index_version),
        ).fetchall()
        return [r["chunk_id"] for r in rows]

    def record_retrieval_event(self, topic_id: str, query: str, top_k: list, source: str,
                               turn_id: str | None = None, conversation_id: str | None = None,
                               index_version: int | None = None, degraded: bool = False) -> None:
        self.con.execute(
            "INSERT INTO retrieval_events(turn_id, conversation_id, topic_id, query, index_version, top_k, source, degraded, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (turn_id, conversation_id, topic_id, query, index_version,
             json.dumps(top_k, ensure_ascii=False), source, int(degraded), now_iso()),
        )

    def purge_document_derived(self, doc_id: str) -> dict:
        """Erase derived rows (all chunker versions) for a document. Original tombstone separate."""
        rows = self.con.execute("SELECT id FROM chunks WHERE document_id=?", (doc_id,)).fetchall()
        ids = [r["id"] for r in rows]
        counts = {"chunks": 0, "embeddings": 0, "entries": 0}
        if ids:
            ph = ",".join("?" * len(ids))
            counts["embeddings"] = self.con.execute(
                f"DELETE FROM embeddings WHERE chunk_id IN ({ph})", ids).rowcount
            counts["entries"] = self.con.execute(
                f"DELETE FROM index_entries WHERE chunk_id IN ({ph})", ids).rowcount
            counts["chunks"] = self.con.execute(
                f"DELETE FROM chunks WHERE id IN ({ph})", ids).rowcount
        return counts

    # ---------- RAG build progress (resumable) ----------

    def create_build(self, topic_id: str, index_version: int, chunker_version: str,
                     embedder_version: str, model: str, dim: int, total: int) -> dict:
        ts = now_iso()
        self.con.execute(
            "INSERT INTO index_builds(topic_id, index_version, chunker_version, embedder_version, model, dim, status, embedded_count, total_count, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?, 'pending', 0, ?, ?, ?)",
            (topic_id, index_version, chunker_version, embedder_version, model, dim, total, ts, ts),
        )
        return self.get_build(topic_id, index_version)

    def get_build(self, topic_id: str, index_version: int) -> dict | None:
        return _row(self.con.execute(
            "SELECT * FROM index_builds WHERE topic_id=? AND index_version=?", (topic_id, index_version)
        ).fetchone())

    def get_active_build(self, topic_id: str) -> dict | None:
        return _row(self.con.execute(
            "SELECT * FROM index_builds WHERE topic_id=? AND status IN ('pending','embedding','failed') "
            "ORDER BY index_version DESC LIMIT 1", (topic_id,)
        ).fetchone())

    def update_build(self, topic_id: str, index_version: int, status: str | None = None,
                     embedded_count: int | None = None, total_count: int | None = None) -> None:
        sets, vals = ["updated_at=?"], [now_iso()]
        if status is not None:
            sets.append("status=?"); vals.append(status)
        if embedded_count is not None:
            sets.append("embedded_count=?"); vals.append(embedded_count)
        if total_count is not None:
            sets.append("total_count=?"); vals.append(total_count)
        vals += [topic_id, index_version]
        self.con.execute(f"UPDATE index_builds SET {', '.join(sets)} WHERE topic_id=? AND index_version=?", vals)

    def next_index_version(self, topic_id: str) -> int:
        row = self.con.execute(
            "SELECT COALESCE(MAX(index_version),0)+1 FROM index_meta WHERE topic_id=?", (topic_id,)
        ).fetchone()
        return row[0]

    def list_topic_chunks(self, topic_id: str, chunker_version: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT c.* FROM chunks c JOIN documents d ON d.id=c.document_id "
            "WHERE c.topic_id=? AND c.chunker_version=? AND d.deleted_at IS NULL ORDER BY c.seq",
            (topic_id, chunker_version),
        ).fetchall()
        return [dict(r) for r in rows]

    def latest_chunker_version(self, topic_id: str) -> str | None:
        row = self.con.execute(
            "SELECT c.chunker_version FROM chunks c JOIN documents d ON d.id=c.document_id "
            "WHERE c.topic_id=? AND d.deleted_at IS NULL ORDER BY c.created_at DESC, c.rowid DESC LIMIT 1",
            (topic_id,),
        ).fetchone()
        return row["chunker_version"] if row else None
