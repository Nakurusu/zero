from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading

from .config import Settings
from .storage.repo import DbBusyError, Repo, now_iso

logger = logging.getLogger("agent.recovery")


class TaskRegistry:
    """Tracks detached generation tasks so shutdown can drain them (D0 3A)."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task] = set()

    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def drain(self, deadline: float) -> tuple[set[asyncio.Task], set[asyncio.Task]]:
        if not self._tasks:
            return set(), set()
        return await asyncio.wait(set(self._tasks), timeout=deadline)


class Recovery:
    """Owner-aware orphan reclaim via instance UUID + heartbeat freshness (D1.5/D8.7).

    Full restart: every old instance's heartbeat goes stale -> all reclaimed.
    Rolling restart: only the restarted instance goes stale -> siblings untouched.
    """

    def __init__(self, repo: Repo, settings: Settings, instance_uuid: str):
        self.repo = repo
        self.settings = settings
        self.instance_uuid = instance_uuid
        self._hb_stop = threading.Event()
        self._hb_thread: threading.Thread | None = None

    def reclaim_now(self, reason: str = "process_restart") -> list[str]:
        try:
            ids = self.repo.reclaim_stale(self.settings.heartbeat_ttl, reason)
        except DbBusyError:
            logger.warning("reclaim skipped this cycle: database busy")
            return []
        for turn_id in ids:
            logger.info("reclaimed orphan turn_id=%s reason=%s", turn_id, reason)
        return ids

    def start_heartbeat_thread(self) -> None:
        """Heartbeat on a dedicated thread + connection so event-loop starvation
        under peak load cannot delay it and trigger false stale reclaim."""
        def worker() -> None:
            con = sqlite3.connect(self.repo.db_path, timeout=0.3, isolation_level=None)
            con.execute("PRAGMA busy_timeout=300")
            while not self._hb_stop.is_set():
                try:
                    con.execute(
                        "INSERT INTO worker_liveness(instance_uuid, last_heartbeat) VALUES(?, ?) "
                        "ON CONFLICT(instance_uuid) DO UPDATE SET last_heartbeat=excluded.last_heartbeat",
                        (self.instance_uuid, now_iso()),
                    )
                except sqlite3.OperationalError:
                    pass  # next beat retries; TTL tolerates a missed beat
                self._hb_stop.wait(self.settings.heartbeat_interval)
            con.close()
        self._hb_thread = threading.Thread(target=worker, daemon=True, name="agent-heartbeat")
        self._hb_thread.start()

    def stop_heartbeat(self) -> None:
        self._hb_stop.set()
        if self._hb_thread:
            self._hb_thread.join(timeout=2)

    async def reaper_loop(self) -> None:
        while True:
            self.reclaim_now()
            await asyncio.sleep(self.settings.heartbeat_ttl)
