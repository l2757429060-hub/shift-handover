"""End-to-end demo: three tasks, one dies, and nothing is lost.

Run with::

    python examples/demo.py

It builds a throwaway workspace under ``.demo`` (delete it afterwards, it is
gitignored), enqueues three tasks, lets one fail on purpose, then prints the
journal, the handover capsule and the queue statistics.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from handover import Journal, Queue, Scheduler, SchedulerConfig, Worklog

ROOT = Path(__file__).resolve().parent.parent / ".demo"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    if ROOT.exists():
        shutil.rmtree(ROOT, ignore_errors=True)
    queue = Queue(ROOT / "queue.db")
    journal = Journal(ROOT)
    worklog = Worklog(ROOT / "worklog")

    worklog.open("build", title="Build the thing", goal="produce a green build")
    worklog.checkpoint(
        "build",
        phase="build",
        did="wrote the module",
        next_actions=["run tests", "fix what breaks"],
        files=["handover/queue.py"],
    )

    queue.add("say hello", [sys.executable, "-c", "print('hello from a slot')"], priority=10)
    queue.add("fail on purpose", [sys.executable, "-c", "raise SystemExit(7)"], max_attempts=1)
    queue.add("say goodbye", [sys.executable, "-c", "print('goodbye')"])

    sched = Scheduler(queue, journal=journal, worklog=worklog, config=SchedulerConfig(max_parallel=2), root=ROOT)
    result = sched.run()
    print("shift finished:", result)
    print("\nstats:", queue.stats())

    print("\n--- journal (last 8) ---")
    for rec in journal.tail(8):
        print(f"{rec.get('ts')} {rec.get('action'):<10} {rec.get('task') or '-':<10} {rec.get('detail','')[:70]}")

    print("\n--- capsule ---")
    print(worklog.capsule("build") or "(none)")

    print("\n--- logs ---")
    for path in sorted((ROOT / "logs").glob("*.log")):
        print(path.name, "->", path.read_text(encoding="utf-8").strip().splitlines()[-1])

    shutil.rmtree(ROOT, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
