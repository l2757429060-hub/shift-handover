"""handover capsules: the thing that survives when a vendor session does not.

Vendor sessions (``--resume <id>``, ``--session-id``) live on someone else's
server and are meaningless to the next CLI. A long task interrupted by a rate
limit therefore restarts from zero unless the state lives *in the repository*.

This module keeps two files per task::

    .handover/worklog/<task>.json   machine-readable, append-only timeline
    .handover/worklog/<task>.md     human-readable, for eyeballing at 3am

A checkpoint is a *contract*: it refuses to be written without a concrete next
action. "Continue" is not a next action. The capsule renderer then spends a
fixed character budget on the things a successor needs, and -- unlike a naive
truncator -- protects the tail (next actions, the rules, the path to the full
log) from ever being cut off.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

CAPSULE_MAX_CHARS = 2400
MAX_SEGMENTS = 60


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _safe(task: str) -> str:
    return "".join(ch for ch in str(task) if ch.isalnum() or ch in "-_.") or "unknown"


def _clip(text: Any, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: max(1, n - 1)] + "…"


class Worklog:
    def __init__(self, root: str | Path = ".handover/worklog", *, repo: str | Path | None = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.repo = Path(repo) if repo else None

    # ---------------------------------------------------------------- files

    def _json(self, task: str) -> Path:
        return self.root / f"{_safe(task)}.json"

    def _md(self, task: str) -> Path:
        return self.root / f"{_safe(task)}.md"

    def load(self, task: str) -> dict[str, Any]:
        blank = {
            "task": task,
            "title": "",
            "goal": "",
            "accept": [],
            "opened_at": "",
            "base_commit": "",
            "segments": [],
            "state": {"status": "unknown", "next": "", "next_actions": [], "open": []},
        }
        path = self._json(task)
        if not path.exists():
            return blank
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return blank
        data.setdefault("segments", [])
        data.setdefault("state", {})
        data.setdefault("accept", [])
        return data

    def save(self, task: str, data: dict[str, Any]) -> None:
        data["segments"] = (data.get("segments") or [])[-MAX_SEGMENTS:]
        path = self._json(task)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
        self._render_md(task, data)

    def _render_md(self, task: str, data: dict[str, Any]) -> None:
        st = data.get("state") or {}
        lines = [f"# {task} {data.get('title') or ''}".rstrip(), ""]
        if data.get("goal"):
            lines += [f"**Goal**: {data['goal']}", ""]
        if data.get("accept"):
            lines.append("**Acceptance**:")
            lines += [f"{i}. {x}" for i, x in enumerate(data["accept"], 1)]
            lines.append("")
        if data.get("base_commit"):
            lines.append(f"**Base commit**: {data['base_commit']}")
        lines += [
            f"**Status**: {st.get('status') or 'unknown'}  **Phase**: {st.get('phase') or '-'}",
            f"**Next**: {st.get('next') or '-'}",
        ]
        if st.get("open"):
            lines.append("**Open questions**: " + "; ".join(str(x) for x in st["open"]))
        if st.get("blockers"):
            lines.append("**Blockers**: " + "; ".join(str(x) for x in st["blockers"]))
        lines += ["", "## Timeline", ""]
        for seg in data.get("segments") or []:
            who = seg.get("platform") or "?"
            lines.append(f"- `{seg.get('at', '')}` **{who}** (rc={seg.get('rc')}, {seg.get('elapsed_s')}s)")
            if seg.get("did"):
                lines.append(f"  - did: {seg['did']}")
            if seg.get("files"):
                lines.append("  - files: " + ", ".join(seg["files"]))
            if seg.get("next"):
                lines.append(f"  - next: {seg['next']}")
            if seg.get("note"):
                lines.append(f"  - note: {seg['note']}")
        try:
            self._md(task).write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass

    # ---------------------------------------------------------------- git context

    def _git(self, *args: str) -> str:
        if self.repo is None:
            return ""
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(self.repo),
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return (proc.stdout or "").strip() if proc.returncode == 0 else ""

    def workspace(self) -> dict[str, Any]:
        status = self._git("status", "--porcelain")
        files = [line for line in status.splitlines() if line.strip()]
        return {
            "head": self._git("rev-parse", "--short", "HEAD"),
            "branch": self._git("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty_count": len(files),
            "dirty": files[:30],
        }

    # ---------------------------------------------------------------- write API

    def open(
        self,
        task: str,
        *,
        title: str = "",
        goal: str = "",
        accept: list[str] | None = None,
        base_commit: str = "",
    ) -> dict[str, Any]:
        data = self.load(task)
        data["opened_at"] = data.get("opened_at") or _now()
        data["title"] = title or data.get("title") or ""
        data["goal"] = goal or data.get("goal") or ""
        if accept:
            data["accept"] = [str(x)[:300] for x in accept if str(x).strip()][:20]
        if base_commit:
            data["base_commit"] = base_commit
        elif not data.get("base_commit"):
            data["base_commit"] = self._git("rev-parse", "--short", "HEAD")
        st = data.setdefault("state", {})
        st["status"] = "in_progress"
        st.setdefault("next_actions", [])
        self.save(task, data)
        return data

    def append(
        self,
        task: str,
        *,
        platform: str = "",
        rc: int | None = None,
        elapsed_s: float | None = None,
        did: str = "",
        files: list[str] | None = None,
        next_step: str = "",
        note: str = "",
        phase: str = "",
        next_actions: list[str] | None = None,
        blockers: list[str] | None = None,
        status: str = "",
    ) -> dict[str, Any]:
        data = self.load(task)
        data["opened_at"] = data.get("opened_at") or _now()
        seg = {
            "at": _now(),
            "platform": platform,
            "rc": rc,
            "elapsed_s": round(elapsed_s, 1) if elapsed_s is not None else None,
            "did": str(did)[:800],
            "files": [str(f) for f in (files or [])][:20],
            "next": str(next_step)[:400],
            "note": str(note)[:400],
            "phase": str(phase)[:40],
        }
        data.setdefault("segments", []).append(seg)
        st = data.setdefault("state", {})
        if next_step:
            st["next"] = next_step
        acts = [str(x).strip() for x in (next_actions or []) if str(x).strip()]
        if acts:
            st["next_actions"] = acts[:20]
            st["next"] = acts[0][:400]
        elif next_step:
            st["next_actions"] = [str(next_step)[:400]]
            st["next"] = str(next_step)[:400]
        if phase:
            st["phase"] = phase
        if files:
            merged = list(dict.fromkeys(list(st.get("files") or []) + [str(f) for f in files]))
            st["files"] = merged[-40:]
        if blockers:
            st["blockers"] = [str(x)[:300] for x in blockers][:20]
        if status:
            st["status"] = status
        elif rc not in (None, 0):
            st["status"] = "blocked" if blockers else "in_progress"
        elif rc == 0 and st.get("status") == "blocked" and not st.get("blockers"):
            st["status"] = "in_progress"
        st["attempt"] = len(data.get("segments") or [])
        st["last_seen_at"] = seg["at"]
        self.save(task, data)
        return data

    def checkpoint(
        self,
        task: str,
        *,
        phase: str,
        did: str,
        next_actions: list[str],
        files: list[str] | None = None,
        blockers: list[str] | None = None,
        platform: str = "",
        rc: int = 0,
        elapsed_s: float | None = None,
        note: str = "",
        status: str = "",
    ) -> dict[str, Any]:
        acts = [str(x).strip() for x in (next_actions or []) if str(x).strip()]
        if not acts:
            raise ValueError("checkpoint requires at least one concrete next action")
        if not str(did or "").strip():
            raise ValueError("checkpoint requires 'did' (what this shift actually finished)")
        data = self.append(
            task,
            platform=platform,
            rc=rc,
            elapsed_s=elapsed_s,
            did=did,
            files=files,
            next_step=acts[0],
            note=note,
            phase=phase,
            next_actions=acts,
            blockers=blockers,
        )
        st = data.setdefault("state", {})
        st["last_checkpoint_at"] = _now()
        st["phase"] = phase
        st["status"] = status or ("blocked" if blockers else "in_progress")
        self.save(task, data)
        return data

    def close(self, task: str, *, summary: str = "", status: str = "done") -> dict[str, Any]:
        data = self.load(task)
        st = data.setdefault("state", {})
        st["status"] = status
        st["next"] = ""
        st["next_actions"] = []
        st["closed_at"] = _now()
        if summary:
            st["summary"] = summary
        self.save(task, data)
        return data

    # ---------------------------------------------------------------- read API

    def resume_packet(self, task: str) -> dict[str, Any]:
        data = self.load(task)
        st = data.get("state") or {}
        segs = data.get("segments") or []
        last = segs[-1] if segs else {}
        ws = self.workspace()
        return {
            "task": task,
            "title": data.get("title") or "",
            "goal": data.get("goal") or "",
            "accept": list(data.get("accept") or []),
            "status": st.get("status") or "unknown",
            "phase": st.get("phase") or "",
            "attempt": st.get("attempt") or len(segs),
            "base_commit": data.get("base_commit") or "",
            "workspace": ws,
            "files": list(st.get("files") or []),
            "last_files": list(last.get("files") or []),
            "last_did": str(last.get("did") or ""),
            "last_platform": str(last.get("platform") or ""),
            "last_at": str(last.get("at") or ""),
            "next_actions": list(st.get("next_actions") or []),
            "blockers": list(st.get("blockers") or []),
            "open": list(st.get("open") or []),
            "worklog_md": str(self._md(task)),
            "worklog_json": str(self._json(task)),
        }

    def capsule(self, task: str, *, max_chars: int = CAPSULE_MAX_CHARS,
                prompt_path: str | Path | None = None) -> str:
        packet = self.resume_packet(task)
        if packet["status"] == "unknown" and not packet["goal"] and not packet["next_actions"]:
            return ""
        head = [f"【Handover capsule v1 | {task}】"]
        if packet["title"]:
            head.append(f"Title: {_clip(packet['title'], 120)}")
        if packet["goal"]:
            head.append(f"Goal: {_clip(packet['goal'], 240)}")
        if packet["accept"]:
            head.append("Acceptance (all must hold):")
            head += [f"{i}. {_clip(x, 120)}" for i, x in enumerate(packet["accept"][:4], 1)]
        else:
            head.append("Acceptance: not recorded -- read the task's acceptance field first")
        head.append(
            f"Status: {packet['status']} | phase: {packet['phase'] or '-'} | "
            f"shift: {packet['attempt'] or 0}"
        )
        ws = packet["workspace"]
        dirty = ws.get("dirty_count")
        base = packet["base_commit"] or "unknown"
        head.append(
            f"Base commit: {base} | HEAD: {ws.get('head') or 'unknown'}"
            + (f" | dirty files: {dirty}" if isinstance(dirty, int) else "")
        )
        if base not in ("", "unknown") and ws.get("head") and base != ws["head"]:
            head.append(
                "Baseline drift: base != HEAD. Diff only files this task touched before "
                "assuming the work is yours."
            )
        if packet["last_did"]:
            head.append(
                f"Previous shift ({packet['last_platform'] or '?'}, "
                f"{packet['last_at'] or '?'}): {_clip(packet['last_did'], 220)}"
            )

        optional: list[str] = []
        if packet["last_files"]:
            optional.append("Files actually touched: " + ", ".join(packet["last_files"][-8:]))
        elif packet["files"]:
            optional.append("Files involved: " + ", ".join(packet["files"][-8:]))
        optional.append(
            "Tests: no verifiable evidence left by the previous shift -- run something "
            "before continuing"
        )

        acts = packet["next_actions"] or []
        tail = []
        if acts:
            tail.append("Next actions (do them in order; checkpoint after each):")
            tail += [f"{i}. {_clip(x, 180)}" for i, x in enumerate(acts[:4], 1)]
        else:
            tail.append("Next action: missing -- read the task and the last segment; do not blindly redo")
        tail.append("Rules: run `git status` first; do not redo finished work; checkpoint after every verifiable step.")
        tail.append(f"Full log: {packet['worklog_md']}")

        head_text = "\n".join(head)
        tail_text = "\n".join(tail)
        budget = max_chars - len(head_text) - len(tail_text) - 2
        chosen = [line for line in optional if len(line) + 1 <= max(0, budget)]
        text = "\n".join(head + chosen + tail)
        if len(text) > max_chars:
            room = max(0, max_chars - len(tail_text) - 1)
            text = head_text[:room] + "\n" + tail_text
            text = text[-max_chars:]
        if prompt_path:
            p = Path(prompt_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text + "\n", encoding="utf-8")
        return text

    def brief(self, task: str, *, max_chars: int = 1800) -> str:
        data = self.load(task)
        segs = data.get("segments") or []
        if not segs and not data.get("goal"):
            return ""
        st = data.get("state") or {}
        lines = [f"【handover context | {task}】"]
        if data.get("goal"):
            lines.append(f"Goal: {data['goal']}")
        lines.append(f"Status: {st.get('status') or 'in_progress'}")
        if len(segs) > 1:
            lines.append(f"This is shift #{len(segs)} -- previous shifts already did work")
        last = segs[-1] if segs else {}
        if last.get("did"):
            lines.append(f"Last shift did: {_clip(last['did'], 220)}")
        files = st.get("files") or last.get("files") or []
        if files:
            lines.append("Files: " + ", ".join(str(f) for f in files[-10:]))
        lines.append(f"Next step: {st.get('next') or 'read the acceptance criteria first'}")
        text = "\n".join(lines)
        return text[:max_chars]

    def timeline(self, task: str) -> str:
        data = self.load(task)
        segs = data.get("segments") or []
        if not segs:
            return f"{task}: no records"
        out = [f"{task} {data.get('title') or ''} ({len(segs)} shifts)"]
        for seg in segs:
            out.append(
                f"{seg.get('at')} {seg.get('platform') or '-'} rc={seg.get('rc')} "
                f"{seg.get('elapsed_s')}s | {str(seg.get('did') or '')[:100]}"
            )
        return "\n".join(out)

    def active(self, limit: int = 30) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for path in sorted(self.root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            st = data.get("state") or {}
            if st.get("status") in ("done", "closed"):
                continue
            rows.append(
                {
                    "task": data.get("task") or path.stem,
                    "title": data.get("title") or "",
                    "status": st.get("status") or "",
                    "next": st.get("next") or "",
                    "shifts": len(data.get("segments") or []),
                }
            )
        return rows[:limit]
