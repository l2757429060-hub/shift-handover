"""The shift supervisor: N slots, one queue, nothing lost when a worker dies.

The scheduler is deliberately boring. It owns four things:

1. **Slots.** How many agents may work at once, and which task each slot holds.
   The slot file is written on every transition so that a crashed supervisor
   leaves a record that can be reconciled instead of guessed at.
2. **Budget.** A daily ceiling, persisted across restarts. Without it, a retry
   loop can spend a month's quota overnight.
3. **Drain.** A stop file, not a SIGKILL. Running tasks finish, no new ones start,
   which is the difference between "stopped" and "half-written output everywhere".
4. **handover.** Before a task runs, its capsule is written to a prompt file and
   exported in the environment. The agent starting the work does not need to
   remember anything; it reads the capsule.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .journal import Journal
from .queue import Queue
from .worklog import Worklog


@dataclass
class SchedulerConfig:
    max_parallel: int = 2
    max_per_day: int = 0
    lease_s: float = 1800
    task_timeout_s: float = 0
    poll_s: float = 1.0
    cwd: str = ""
    lanes: tuple[str, ...] = ()
    capsule: bool = True


class Scheduler:
    def __init__(
        self,
        queue: Queue,
        *,
        journal: Journal | None = None,
        worklog: Worklog | None = None,
        config: SchedulerConfig | None = None,
        root: str | Path = ".handover",
    ):
        self.queue = queue
        self.journal = journal or Journal(root)
        self.worklog = worklog or Worklog(Path(root) / "worklog")
        self.config = config or SchedulerConfig()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = self.root / "scheduler_state.json"
        self.stop_file = self.root / "stop"
        self.logs = self.root / "logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._state = self._load_state()
        self._running: dict[str, dict[str, Any]] = {}

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        today = date.today().isoformat()
        if data.get("day") != today:
            data = {"day": today, "count": 0, "slots": []}
        data.setdefault("count", 0)
        data.setdefault("slots", [])
        return data

    def _save_state(self) -> None:
        self._state["slots"] = list(self._running.values())
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def status(self) -> dict[str, Any]:
        return {
            "queue": self.queue.stats(),
            "config": self.config.__dict__,
            "count_today": self._state.get("count", 0),
            "running": list(self._running.values()),
            "draining": self.stop_file.exists(),
        }

    def drain(self) -> None:
        self.stop_file.write_text(
            json.dumps({"at": time.time(), "by": os.getpid()}) + "\n", encoding="utf-8"
        )
        self.journal.append("drain", detail="stop file written; finish running tasks")

    def resume(self) -> None:
        try:
            self.stop_file.unlink()
        except OSError:
            pass
        self.journal.append("resume", detail="stop file removed")

    def reconcile(self) -> dict[str, Any]:
        alive: list[dict[str, Any]] = []
        dropped = 0
        for slot in self._state.get("slots") or []:
            pid = slot.get("pid")
            age = time.time() - float(slot.get("started_at") or 0)
            ok = True
            if os.name == "posix" and isinstance(pid, int):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    ok = False
                except PermissionError:
                    ok = True
            if age > self.config.lease_s * 2:
                ok = False
            if ok:
                alive.append(slot)
            else:
                dropped += 1
        self._state["slots"] = alive
        self._save_state()
        reclaimed = self.queue.reclaim_expired()
        if dropped or reclaimed:
            self.journal.append(
                "reconcile",
                detail=f"slots dropped={dropped} leases reclaimed={len(reclaimed)}",
            )
        return {"slots_dropped": dropped, "leases_reclaimed": reclaimed}

    def _prepare_capsule(self, task: dict[str, Any]) -> str:
        if not self.config.capsule:
            return ""
        text = self.worklog.capsule(task["id"])
        if not text:
            return ""
        path = self.root / "prompts" / f"{task['id']}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
        return str(path)

    def _run_task(self, task: dict[str, Any], slot: int) -> int | None:
        cmd = task.get("cmd") or {}
        capsule_path = self._prepare_capsule(task)
        env = dict(os.environ)
        env["handover_TASK"] = task["id"]
        env["handover_SLOT"] = str(slot)
        if capsule_path:
            env["handover_CAPSULE"] = capsule_path
        log_path = self.logs / f"{task['id']}.log"
        argv = cmd.get("argv") if isinstance(cmd, dict) else None
        shell = cmd.get("shell") if isinstance(cmd, dict) else str(cmd)
        cwd = task.get("cwd") or self.config.cwd or None
        started = time.time()
        try:
            proc = subprocess.run(
                argv if argv else shell,
                cwd=cwd,
                env=env,
                shell=not bool(argv),
                capture_output=True,
                text=True,
                errors="replace",
                timeout=self.config.task_timeout_s or None,
            )
            output = (proc.stdout or "") + (proc.stderr or "")
            rc = proc.returncode
        except subprocess.TimeoutExpired as exc:
            output = f"[timeout after {self.config.task_timeout_s}s]\n{exc.stdout or ''}"
            rc = 124
        except (OSError, ValueError) as exc:
            output = f"[scheduler error] {exc}\n"
            rc = 125
        with log_path.open("a", encoding="utf-8") as out:
            out.write(f"\n===== {task['id']} slot={slot} at={started:.3f} =====\n")
            if capsule_path:
                out.write(f"[capsule] {capsule_path}\n")
            out.write(output if output.endswith("\n") else output + "\n")
        elapsed = time.time() - started
        if rc == 0:
            self.queue.complete(task["id"], result={"rc": rc, "elapsed_s": round(elapsed, 1)})
            self.journal.append(
                "done",
                task=task["id"],
                detail=f"{task['title'][:120]} (slot {slot}, {elapsed:.1f}s)",
            )
            self.worklog.append(
                task["id"],
                platform=f"slot:{slot}",
                rc=0,
                elapsed_s=elapsed,
                did=task["title"] or "task finished",
                status="done",
            )
        else:
            status = self.queue.fail(task["id"], error=f"exit={rc}", retry=True, exit_code=rc)
            self.journal.append(
                "fail",
                task=task["id"],
                detail=f"exit={rc} -> {status} ({task['title'][:80]})",
            )
            self.worklog.append(
                task["id"],
                platform=f"slot:{slot}",
                rc=rc,
                elapsed_s=elapsed,
                did=f"failed with exit {rc}",
                note=f"will retry: {status == 'pending'}",
            )
        return rc

    def _worker(self, task: dict[str, Any], slot: int) -> None:
        try:
            self._run_task(task, slot)
        finally:
            with self._lock:
                self._running.pop(task["id"], None)
                self._state["count"] = int(self._state.get("count", 0)) + 1
                self._save_state()

    def run_once(self, limit: int | None = None) -> int:
        self.reconcile()
        ran = 0
        while limit is None or ran < limit:
            task = self.queue.claim("scheduler:once", self.config.lease_s, lanes=self.config.lanes)
            if not task:
                break
            self.journal.append("claim", task=task["id"], detail="once")
            self._run_task(task, 0)
            ran += 1
        return ran

    def run(self) -> dict[str, Any]:
        self.reconcile()
        started = time.time()
        with ThreadPoolExecutor(max_workers=self.config.max_parallel) as pool:
            while True:
                draining = self.stop_file.exists()
                with self._lock:
                    running = len(self._running)
                    budget_left = (
                        self.config.max_per_day <= 0
                        or int(self._state.get("count", 0)) < self.config.max_per_day
                    )
                if not draining and budget_left:
                    while running < self.config.max_parallel:
                        task = self.queue.claim(
                            f"slot:{running + 1}", self.config.lease_s, lanes=self.config.lanes
                        )
                        if not task:
                            break
                        slot = running + 1
                        with self._lock:
                            self._running[task["id"]] = {
                                "slot": slot,
                                "pid": os.getpid(),
                                "task": task["id"],
                                "title": task["title"],
                                "started_at": time.time(),
                            }
                            self._save_state()
                        self.journal.append("claim", task=task["id"], detail=f"slot {slot}")
                        pool.submit(self._worker, task, slot)
                        running += 1
                if draining and running == 0:
                    break
                if not draining and running == 0 and not budget_left:
                    break
                if not draining and running == 0 and self.queue.stats()["pending"] == 0:
                    break
                time.sleep(self.config.poll_s)
            while True:
                with self._lock:
                    running = len(self._running)
                if running == 0:
                    break
                time.sleep(self.config.poll_s)
        return {
            "elapsed_s": round(time.time() - started, 1),
            "count_today": self._state.get("count", 0),
            "queue": self.queue.stats(),
        }
