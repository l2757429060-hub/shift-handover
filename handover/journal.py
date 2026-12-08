"""Append-only journal with two streams.

The original system wrote human-readable ``EVT=...`` lines into the same file as
JSON records. On 21,384 lines, 786 of them could not be parsed -- and for a long
time that looked like corruption. It was not: it was two encodings sharing one
sink. This module keeps them apart.

* ``journal.jsonl`` -- one JSON object per line, for machines.
* ``events.log``   -- one ``EVT=`` line per event, for humans and ``grep``.

Both are append-only, written with a single ``os.write`` per record so that
concurrent writers cannot interleave half-lines. Nothing in this module
rewrites history; the only destructive operation is rotation.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

_MAX_LINE = 8 * 1024


def _iso(ts: float | None = None) -> str:
    ts = time.time() if ts is None else ts
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


class Journal:
    def __init__(self, root: str | Path = ".handover", *, rotate_bytes: int = 32 * 1024 * 1024):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.jsonl = self.root / "journal.jsonl"
        self.events = self.root / "events.log"
        self.rotate_bytes = rotate_bytes

    # ---------------------------------------------------------------- write

    def append(
        self,
        action: str,
        *,
        actor: str = "",
        task: str = "",
        target: str = "",
        detail: str = "",
        **extra: Any,
    ) -> dict[str, Any]:
        now = time.time()
        record = {
            "ts": _iso(now),
            "id": f"{int(now * 1000)}-{uuid.uuid4().hex[:6]}",
            "actor": actor,
            "action": action,
            "task": task,
            "target": target,
            "detail": str(detail)[:2000],
            **extra,
        }
        self._rotate_if_needed()
        payload = (json.dumps(record, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        self._append_bytes(self.jsonl, payload)
        line = (
            f"EVT={action} task={task or '-'} target={target or '-'} "
            f"actor={actor or '-'} at={record['ts']} detail={str(detail)[:400]}"
        )
        self._append_bytes(self.events, (line + "\n").encode("utf-8"))
        return record

    def _append_bytes(self, path: Path, payload: bytes) -> None:
        if len(payload) > _MAX_LINE:
            payload = payload[:_MAX_LINE] + b"...\n"
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o644)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)

    def _rotate_if_needed(self) -> None:
        if self.rotate_bytes <= 0:
            return
        try:
            if self.jsonl.exists() and self.jsonl.stat().st_size >= self.rotate_bytes:
                self.jsonl.replace(self.jsonl.with_suffix(".jsonl.1"))
                self.events.replace(self.events.with_suffix(".log.1"))
        except OSError:
            pass

    # ---------------------------------------------------------------- read

    def iter_records(self) -> Iterator[dict[str, Any]]:
        if not self.jsonl.exists():
            return
        with self.jsonl.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    continue

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        rows = list(self.iter_records())
        return rows[-max(1, n):]

    def find(self, *, task: str = "", action: str = "", limit: int = 200) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rec in self.iter_records():
            if task and rec.get("task") != task:
                continue
            if action and rec.get("action") != action:
                continue
            out.append(rec)
            if len(out) >= limit:
                break
        return out

    def health(self) -> dict[str, Any]:
        """Report parse health without pretending text lines are corruption."""
        total = bad = 0
        for line in (self.jsonl.read_text(encoding="utf-8", errors="replace").splitlines() if self.jsonl.exists() else []):
            if not line.strip():
                continue
            total += 1
            try:
                json.loads(line)
            except ValueError:
                bad += 1
        return {
            "json_records": total,
            "bad_lines": bad,
            "events_lines": len(self.events.read_text(encoding="utf-8", errors="replace").splitlines()) if self.events.exists() else 0,
        }
