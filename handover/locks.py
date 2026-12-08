"""Cross-process repository write lock.

Several agents editing one working tree is the first wall any multi-agent setup
hits. Two writes interleave, a half-committed change confuses the next agent, and
nobody can tell who broke it. This lock serialises writes and leaves a history
of every holder, so a collision can be attributed after the fact.

It is intentionally a *file* lock, not a database row: the thing being protected
(``git add/commit``) is outside any database, and a lock that lives next to the
resource is easier to inspect when everything is on fire.

Staleness: on POSIX the holder PID is checked; on Windows only age is used, because
``os.kill(pid, 0)`` is not a safe probe there. A stale lock is reclaimed and the
event is written to the history file -- never silently deleted.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any


class LockTimeout(TimeoutError):
    pass


class RepoLock:
    def __init__(
        self,
        path: str | Path = ".handover/repo.lock",
        *,
        stale_s: float = 900,
        history: str | Path | None = None,
    ):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stale_s = float(stale_s)
        self.history = Path(history) if history else self.path.with_suffix(".history.jsonl")
        self.token = ""

    # ---------------------------------------------------------------- helpers

    def _read(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _append_history(self, event: dict[str, Any]) -> None:
        line = json.dumps({"at": time.time(), **event}, ensure_ascii=False)
        fd = os.open(self.history, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o644)
        try:
            os.write(fd, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd)

    def _stale(self, holder: dict[str, Any]) -> bool:
        try:
            age = time.time() - float(holder.get("acquired_at") or 0)
        except (TypeError, ValueError):
            age = self.stale_s + 1
        if age > self.stale_s:
            return True
        pid = holder.get("pid")
        if os.name == "posix" and isinstance(pid, int):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
        return False

    # ---------------------------------------------------------------- API

    def acquire(self, by: str = "", *, wait_s: float = 0, poll_s: float = 0.2) -> dict[str, Any]:
        """Take the lock, or raise ``LockTimeout`` after ``wait_s``."""
        deadline = time.time() + max(0, wait_s)
        while True:
            self.token = uuid.uuid4().hex
            payload = {
                "by": by,
                "pid": os.getpid(),
                "token": self.token,
                "acquired_at": time.time(),
            }
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                try:
                    os.write(fd, json.dumps(payload).encode("utf-8"))
                finally:
                    os.close(fd)
                self._append_history({"event": "acquire", "by": by, "pid": os.getpid(), "token": self.token})
                return payload
            except FileExistsError:
                holder = self._read()
                if holder and self._stale(holder):
                    self._append_history(
                        {
                            "event": "reclaim",
                            "by": by,
                            "stale_holder": holder.get("by") or "",
                            "stale_pid": holder.get("pid"),
                            "stale_age_s": round(time.time() - float(holder.get("acquired_at") or 0), 1),
                        }
                    )
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                if time.time() >= deadline:
                    raise LockTimeout(
                        f"lock held by {holder.get('by') or '?'} (pid {holder.get('pid')})"
                    )
                time.sleep(poll_s)

    def release(self) -> bool:
        """Release only if we still own it; otherwise leave the holder's lock alone."""
        holder = self._read()
        if holder.get("token") != self.token:
            return False
        try:
            self.path.unlink()
        except OSError:
            return False
        self._append_history({"event": "release", "by": holder.get("by") or "", "pid": os.getpid()})
        return True

    def holder(self) -> dict[str, Any]:
        return self._read()

    def __enter__(self) -> "RepoLock":
        self.acquire(wait_s=0)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
