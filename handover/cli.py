"""Command line interface: ``python -m handover``."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .channels import ChannelRegistry
from .journal import Journal
from .locks import LockTimeout, RepoLock
from .pushguard import push, retry_outbox
from .queue import Queue
from .scheduler import Scheduler, SchedulerConfig
from .worklog import CAPSULE_MAX_CHARS, Worklog


def _force_utf8() -> None:
    """Windows consoles default to cp1252/cp936; Chinese task titles would crash."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="handover", description="Agent shift handover toolkit")
    ap.add_argument("--root", default=".handover", help="state directory (default: .handover)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create the state directory")

    p_add = sub.add_parser("add", help="enqueue a task")
    p_add.add_argument("title")
    p_add.add_argument("--shell", default="", help="shell string to run")
    p_add.add_argument("--lane", default="default")
    p_add.add_argument("--priority", type=int, default=0)
    p_add.add_argument("--max-attempts", type=int, default=3)
    p_add.add_argument("--cwd", default="")
    p_add.add_argument("--payload", default="{}", help="JSON object stored with the task")
    p_add.add_argument("argv", nargs=argparse.REMAINDER, help="argv after --")

    p_list = sub.add_parser("list", help="list tasks")
    p_list.add_argument("--status", default=None)
    p_list.add_argument("--lane", default=None)
    p_list.add_argument("--limit", type=int, default=30)

    sub.add_parser("stats", help="queue and scheduler statistics")

    p_run = sub.add_parser("run", help="run the shift")
    p_run.add_argument("--max-parallel", type=int, default=2)
    p_run.add_argument("--max-per-day", type=int, default=0)
    p_run.add_argument("--lease", type=float, default=1800)
    p_run.add_argument("--timeout", type=float, default=0)
    p_run.add_argument("--lanes", default="")
    p_run.add_argument("--once", action="store_true", help="sequential, then exit")

    sub.add_parser("drain", help="finish running tasks, claim no new ones")
    sub.add_parser("resume", help="clear the drain flag")

    p_wl = sub.add_parser("worklog", help="handover capsules")
    wl = p_wl.add_subparsers(dest="wl_cmd", required=True)
    p_wl_open = wl.add_parser("open")
    p_wl_open.add_argument("task")
    p_wl_open.add_argument("--title", default="")
    p_wl_open.add_argument("--goal", default="")
    p_wl_open.add_argument("--accept", action="append", default=[])
    p_wl_open.add_argument("--base-commit", default="")
    p_wl_ck = wl.add_parser("checkpoint")
    p_wl_ck.add_argument("task")
    p_wl_ck.add_argument("--phase", required=True)
    p_wl_ck.add_argument("--did", required=True)
    p_wl_ck.add_argument("--next", dest="next_actions", action="append", required=True)
    p_wl_ck.add_argument("--file", action="append", default=[])
    p_wl_ck.add_argument("--blocker", action="append", default=[])
    p_wl_ck.add_argument("--platform", default="")
    p_wl_cap = wl.add_parser("capsule")
    p_wl_cap.add_argument("task")
    p_wl_cap.add_argument("--max-chars", type=int, default=CAPSULE_MAX_CHARS)
    p_wl_cap.add_argument("--json", action="store_true")
    p_wl_show = wl.add_parser("show")
    p_wl_show.add_argument("task")
    wl.add_parser("list")

    p_ch = sub.add_parser("channel", help="channel registry")
    ch = p_ch.add_subparsers(dest="ch_cmd", required=True)
    p_ch_add = ch.add_parser("add")
    p_ch_add.add_argument("id")
    p_ch_add.add_argument("--weight", type=float, default=1.0)
    p_ch_add.add_argument("--cost", type=float, default=0.0)
    p_ch_add.add_argument("--quota", type=int, default=0)
    ch.add_parser("list")
    ch.add_parser("select")
    p_ch_pause = ch.add_parser("pause")
    p_ch_pause.add_argument("id")
    p_ch_pause.add_argument("--off", action="store_true", help="unpause")
    p_ch_enable = ch.add_parser("enable")
    p_ch_enable.add_argument("id")
    p_ch_enable.add_argument("--off", action="store_true")
    p_ch_report = ch.add_parser("report")
    p_ch_report.add_argument("id")
    p_ch_report.add_argument("--ok", action="store_true")
    p_ch_report.add_argument("--rate-limited", action="store_true")
    p_ch_report.add_argument("--retry-after", type=float, default=0)
    p_ch_report.add_argument("--error", default="")

    p_j = sub.add_parser("journal")
    j = p_j.add_subparsers(dest="j_cmd", required=True)
    p_j_tail = j.add_parser("tail")
    p_j_tail.add_argument("-n", type=int, default=20)
    j.add_parser("health")

    p_push = sub.add_parser("push", help="push with classification, outbox and proof")
    p_push.add_argument("--branch", default=None)
    p_push.add_argument("--remote", default="origin")
    p_push.add_argument("--proxy", default=None, help="e.g. http://127.0.0.1:7890")
    p_push.add_argument("--retry", action="store_true", help="retry pending outbox jobs")

    p_lock = sub.add_parser("lock", help="repository write lock")
    p_lock.add_argument("--wait", type=float, default=0)
    p_lock.add_argument("--by", default=os.environ.get("USER", ""))
    p_lock.add_argument("--release", action="store_true")

    return ap


def main(argv: list[str] | None = None) -> int:
    _force_utf8()
    args = _build_parser().parse_args(argv)
    root = Path(args.root)
    queue = Queue(root / "queue.db")
    journal = Journal(root)
    worklog = Worklog(root / "worklog", repo=Path.cwd())

    if args.cmd == "init":
        root.mkdir(parents=True, exist_ok=True)
        worklog.root.mkdir(parents=True, exist_ok=True)
        print(f"initialised {root.resolve()}")
        return 0

    if args.cmd == "add":
        argv_list = [x for x in args.argv if x != "--"]
        if not argv_list and not args.shell:
            print("need either an argv after -- or --shell", file=sys.stderr)
            return 2
        try:
            payload = json.loads(args.payload)
        except ValueError:
            print("--payload must be a JSON object", file=sys.stderr)
            return 2
        tid = queue.add(
            args.title,
            args.shell if args.shell else argv_list,
            cwd=args.cwd,
            lane=args.lane,
            priority=args.priority,
            payload=payload,
            max_attempts=args.max_attempts,
        )
        print(tid)
        return 0

    if args.cmd == "list":
        for task in queue.list(status=args.status, lane=args.lane, limit=args.limit):
            print(
                f"{task['id']:<14} {task['status']:<12} a={task['attempts']}/{task['max_attempts']} "
                f"{task['lane']:<10} {task['title'][:50]}"
            )
        return 0

    if args.cmd == "stats":
        print(json.dumps(queue.stats(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "run":
        lanes = tuple(x for x in args.lanes.split(",") if x) if args.lanes else ()
        cfg = SchedulerConfig(
            max_parallel=args.max_parallel,
            max_per_day=args.max_per_day,
            lease_s=args.lease,
            task_timeout_s=args.timeout,
            lanes=lanes,
        )
        sched = Scheduler(queue, journal=journal, worklog=worklog, config=cfg, root=root)
        if args.once:
            print(f"ran {sched.run_once()} tasks")
        else:
            print(json.dumps(sched.run(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "drain":
        sched = Scheduler(queue, journal=journal, worklog=worklog, root=root)
        sched.drain()
        print("drain flag set")
        return 0

    if args.cmd == "resume":
        sched = Scheduler(queue, journal=journal, worklog=worklog, root=root)
        sched.resume()
        print("drain flag cleared")
        return 0

    if args.cmd == "worklog":
        if args.wl_cmd == "open":
            worklog.open(
                args.task,
                title=args.title,
                goal=args.goal,
                accept=args.accept,
                base_commit=args.base_commit,
            )
            print(f"opened {args.task}")
            return 0
        if args.wl_cmd == "checkpoint":
            try:
                worklog.checkpoint(
                    args.task,
                    phase=args.phase,
                    did=args.did,
                    next_actions=args.next_actions,
                    files=args.file,
                    blockers=args.blocker,
                    platform=args.platform,
                )
            except ValueError as exc:
                print(f"CHECKPOINT_INVALID {exc}", file=sys.stderr)
                return 2
            print(f"checkpoint written for {args.task}")
            return 0
        if args.wl_cmd == "capsule":
            if args.json:
                print(json.dumps(worklog.resume_packet(args.task), ensure_ascii=False, indent=2))
                return 0
            text = worklog.capsule(args.task, max_chars=args.max_chars)
            print(text or f"{args.task}: no handover record")
            return 0 if text else 1
        if args.wl_cmd == "show":
            print(worklog.timeline(args.task))
            return 0
        rows = worklog.active()
        for row in rows:
            print(f"{row['task']:<14} {row['status']:<12} {row['shifts']:>2} shifts {row['title'][:40]}")
        return 0

    if args.cmd == "channel":
        reg = ChannelRegistry(root / "channels.json")
        if args.ch_cmd == "add":
            reg.add(args.id, weight=args.weight, cost_per_call=args.cost, quota_daily=args.quota)
            print(f"added {args.id}")
            return 0
        if args.ch_cmd == "list":
            for ch in reg.load().values():
                state = "available" if ch.available(__import__("time").time()) else "blocked"
                print(
                    f"{ch.id:<22} {state:<10} ok={ch.success} fail={ch.failure} "
                    f"streak={ch.streak} used={ch.used_today}/{ch.quota_daily or '-'}"
                )
            return 0
        if args.ch_cmd == "select":
            ch = reg.select()
            print(ch.id if ch else "no channel available")
            return 0 if ch else 1
        if args.ch_cmd == "pause":
            reg.pause(args.id, not args.off)
            print("unpaused" if args.off else "paused")
            return 0
        if args.ch_cmd == "enable":
            reg.enable(args.id, not args.off)
            print("disabled" if args.off else "enabled")
            return 0
        if args.ch_cmd == "report":
            ch = reg.report(
                args.id,
                args.ok,
                rate_limited=args.rate_limited,
                retry_after_s=args.retry_after,
                error=args.error,
            )
            print(ch.id if ch else "unknown channel")
            return 0 if ch else 1

    if args.cmd == "journal":
        if args.j_cmd == "tail":
            for rec in journal.tail(args.n):
                print(f"{rec.get('ts')} {rec.get('action'):<10} {rec.get('task') or '-':<14} {rec.get('detail','')[:90]}")
            return 0
        print(json.dumps(journal.health(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "push":
        if args.retry:
            print(json.dumps(retry_outbox(Path.cwd(), proxy=args.proxy, remote=args.remote), ensure_ascii=False, indent=2))
            return 0
        res = push(Path.cwd(), branch=args.branch, remote=args.remote, proxy=args.proxy)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.cmd == "lock":
        lock = RepoLock(root / "repo.lock")
        if args.release:
            print("released" if lock.release() else "not the holder")
            return 0
        try:
            data = lock.acquire(args.by, wait_s=args.wait)
        except LockTimeout as exc:
            print(f"LOCK_TIMEOUT {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "holder": data["by"], "pid": data["pid"]}))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
