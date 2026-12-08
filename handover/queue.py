"""Durable task queue with leases.

The queue is the "personnel system" of a shift of agents: a task is not just a
row, it is a unit of work that can be *claimed*, can *expire*, can be *retried*,
and can be *reclaimed* when the worker holding it dies.

Design choices worth calling out:

* **SQLite, WAL mode.** Concurrency is the whole point; a JSON file rewritten by
  several workers loses writes exactly when things go wrong.
* **Leases, not locks.** A worker that dies must not block a task forever. Every
  claim carries a deadline; ``reclaim_expired`` returns orphaned work to the
  pool. This gives at-least-once execution, which is the honest guarantee for
  agents that can be killed at any moment.
* **Attempts are counted on claim, not on failure.** A worker that is killed
  mid-task has still consumed an attempt; otherwise a task that reliably kills
  its worker would loop forever.
* **Retry policy is explicit.** ``fail(..., retry=False)`` is how a caller says
  "this is not transient, stop burning quota on it".
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

PENDING = "pending"
RUNNING = "in_progress"
DONE = "done"
FAILED = "failed"
DROPPED = "dropped"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL DEFAULT '',
    cmd          TEXT NOT NULL,
    cwd          TEXT NOT NULL DEFAULT '',
    lane         TEXT NOT NULL DEFAULT 'default',
    priority     INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'pending',
    attempts     INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    claimed_by   TEXT NOT NULL DEFAULT '',
    lease_until  REAL NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    started_at   REAL NOT NULL DEFAULT 0,
    finished_at  REAL NOT NULL DEFAULT 0,
    exit_code    INTEGER,
    error        TEXT NOT NULL DEFAULT '',
    result       TEXT NOT NULL DEFAULT '{}',
    payload      TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_tasks_pick
    ON tasks (status, priority DESC, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_tasks_lane ON tasks (lane, status);
"""


def _now() -> float:
    return time.time()


def _task(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for key in ("cmd", "result", "payload"):
        try:
            data[key] = json.loads(data[key])
        except (TypeError, ValueError):
            pass
    data["age_s"] = round(_now() - float(data.get("created_at") or 0), 1)
    data["lease_left_s"] = (
        round(float(data["lease_until"]) - _now(), 1)
        if data.get("status") == RUNNING
        else None
    )
    return data


class Queue:
    """A task queue backed by a single SQLite file."""

    def __init__(self, path: str | Path = ".handover/queue.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(_SCHEMA)

    # ---------------------------------------------------------------- plumbing

    def _open_raw(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def _conn(self):
        """One connection per operation, always closed: Windows holds file handles."""
        conn = self._open_raw()
        try:
            yield conn
        finally:
            conn.close()

    # ---------------------------------------------------------------- writes

    def add(
        self,
        title: str,
        cmd: list[str] | str,
        *,
        cwd: str = "",
        lane: str = "default",
        priority: int = 0,
        payload: dict | None = None,
        max_attempts: int = 3,
        task_id: str | None = None,
    ) -> str:
        """Add a task. ``cmd`` is either an argv list (preferred) or a shell string."""
        tid = task_id or f"t-{uuid.uuid4().hex[:8]}"
        stored = json.dumps(
            {"argv": cmd} if isinstance(cmd, (list, tuple)) else {"shell": str(cmd)},
            ensure_ascii=False,
        )
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO tasks (id, title, cmd, cwd, lane, priority, payload, "
                "max_attempts, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    tid,
                    title,
                    stored,
                    cwd,
                    lane or "default",
                    int(priority),
                    json.dumps(payload or {}, ensure_ascii=False),
                    max(1, int(max_attempts)),
                    _now(),
                ),
            )
        return tid

    def claim(
        self,
        worker: str,
        lease_s: float = 1800,
        *,
        lanes: Iterable[str] | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Atomically take one pending task. Returns ``None`` when the pool is empty."""
        now = _now() if now is None else now
        lanes = list(lanes or [])
        lane_sql = ""
        params: list[Any] = []
        if lanes:
            lane_sql = " AND lane IN (" + ",".join("?" for _ in lanes) + ")"
            params.extend(lanes)
        conn = self._open_raw()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM tasks WHERE status=? AND attempts < max_attempts"
                + lane_sql
                + " ORDER BY priority DESC, created_at ASC LIMIT 1",
                [PENDING, *params],
            ).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return None
            conn.execute(
                "UPDATE tasks SET status=?, claimed_by=?, lease_until=?, attempts=attempts+1, "
                "started_at=CASE WHEN started_at=0 THEN ? ELSE started_at END WHERE id=?",
                (RUNNING, worker, now + lease_s, now, row["id"]),
            )
            conn.execute("COMMIT")
            fresh = conn.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone()
            return _task(fresh)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def heartbeat(self, task_id: str, worker: str, lease_s: float = 1800) -> bool:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE tasks SET lease_until=? WHERE id=? AND status=? AND claimed_by=?",
                (_now() + lease_s, task_id, RUNNING, worker),
            )
            return cur.rowcount > 0

    def complete(self, task_id: str, worker: str = "", result: dict | None = None) -> bool:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE tasks SET status=?, claimed_by='', lease_until=0, finished_at=?, "
                "exit_code=0, error='', result=? WHERE id=? AND status=?",
                (
                    DONE,
                    _now(),
                    json.dumps(result or {}, ensure_ascii=False, default=str),
                    task_id,
                    RUNNING,
                ),
            )
            return cur.rowcount > 0

    def fail(
        self,
        task_id: str,
        error: str = "",
        *,
        retry: bool = True,
        exit_code: int | None = None,
    ) -> str:
        """Mark a failure. Returns the resulting status (pending / failed)."""
        conn = self._open_raw()
        try:
            row = conn.execute(
                "SELECT attempts, max_attempts FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if row is None:
                return FAILED
            again = retry and row["attempts"] < row["max_attempts"]
            status = PENDING if again else FAILED
            conn.execute(
                "UPDATE tasks SET status=?, claimed_by='', lease_until=0, error=?, "
                "exit_code=?, finished_at=? WHERE id=?",
                (
                    status,
                    str(error)[-2000:],
                    exit_code,
                    0 if again else _now(),
                    task_id,
                ),
            )
            return status
        finally:
            conn.close()

    def release(self, task_id: str, reason: str = "released") -> bool:
        """Give a task back voluntarily, without consuming the retry budget."""
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE tasks SET status=?, claimed_by='', lease_until=0, error=? "
                "WHERE id=? AND status=?",
                (PENDING, reason, task_id, RUNNING),
            )
            return cur.rowcount > 0

    def drop(self, task_id: str, reason: str = "") -> bool:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE tasks SET status=?, error=?, finished_at=? WHERE id=?",
                (DROPPED, reason, _now(), task_id),
            )
            return cur.rowcount > 0

    def reclaim_expired(self, now: float | None = None) -> list[str]:
        """Return tasks whose lease expired to the pool. Call this on every start."""
        now = _now() if now is None else now
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id FROM tasks WHERE status=? AND lease_until > 0 AND lease_until < ?",
                (RUNNING, now),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                conn.executemany(
                    "UPDATE tasks SET status=?, claimed_by='', lease_until=0, "
                    "error='lease expired' WHERE id=?",
                    [(PENDING, i) for i in ids],
                )
        return ids

    def reconcile(self) -> dict[str, int]:
        """Cheap self-check: expired leases + tasks stuck running with no claimer."""
        reclaimed = self.reclaim_expired()
        with self._conn() as conn:
            ghosts = conn.execute(
                "SELECT COUNT(*) AS n FROM tasks WHERE status=? AND claimed_by=''",
                (RUNNING,),
            ).fetchone()["n"]
        return {"reclaimed": len(reclaimed), "ghost_running": int(ghosts)}

    # ---------------------------------------------------------------- reads

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return _task(row) if row else None

    def list(
        self,
        *,
        status: str | None = None,
        lane: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM tasks"
        where, params = [], []
        if status:
            where.append("status=?")
            params.append(status)
        if lane:
            where.append("lane=?")
            params.append(lane)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY priority DESC, created_at ASC LIMIT ?"
        params.append(int(limit))
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_task(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with self._conn() as conn:
            counts = {
                r["status"]: r["n"]
                for r in conn.execute(
                    "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"
                ).fetchall()
            }
            active = conn.execute(
                "SELECT COUNT(*) AS n FROM tasks WHERE status=?", (RUNNING,)
            ).fetchone()["n"]
        return {
            "counts": counts,
            "pending": counts.get(PENDING, 0),
            "running": int(active),
            "done": counts.get(DONE, 0),
            "failed": counts.get(FAILED, 0),
            "dropped": counts.get(DROPPED, 0),
            "total": sum(counts.values()),
        }
