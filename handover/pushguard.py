"""Push guard: never pretend a push succeeded.

A multi-agent fleet produces commits faster than a human can review them, and
network failures are routine: dead proxies, expired tokens, protected branches,
and diverged histories. The dangerous failure is not the error itself -- it is
an agent that reports "pushed" because it did not check the exit code, or that
retries a protected-branch rejection forever.

This module:

* runs the push and inspects both exit code and stderr;
* classifies the failure (``NETWORK_DOWN`` / ``AUTH`` / ``REJECTED`` / ``PROTECTED``);
* writes a job to an outbox instead of silently dropping the commit;
* verifies success by comparing the remote ref with local HEAD, because
  "update ref: 200" is not proof that the content arrived.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

AUTH = "AUTH"
PROTECTED = "PROTECTED"
REJECTED = "REJECTED"
NETWORK_DOWN = "NETWORK_DOWN"
CONFIG = "CONFIG"
UNKNOWN = "UNKNOWN"

_PATTERNS = [
    (AUTH, re.compile(r"authentication failed|bad credentials|401|403|permission denied", re.I)),
    (PROTECTED, re.compile(r"protected branch|hook declined|pre-receive hook", re.I)),
    (REJECTED, re.compile(r"non-fast-forward|fetch first|diverged|rejected", re.I)),
    (
        CONFIG,
        re.compile(r"does not appear to be a git repository|could not read from remote repository|no such remote", re.I),
    ),
    (
        NETWORK_DOWN,
        re.compile(
            r"could not resolve|connection reset|timed out|timeout|proxy|failed to connect|"
            r"network is unreachable|connection refused",
            re.I,
        ),
    ),
]


def classify(text: str) -> str:
    for label, pattern in _PATTERNS:
        if pattern.search(text or ""):
            return label
    return UNKNOWN


def _git(args: list[str], cwd: str, env: dict[str, str] | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        errors="replace",
        env=env,
        timeout=timeout,
    )


def _env(proxy: str | None) -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if proxy:
        env["HTTPS_PROXY"] = proxy
        env["HTTP_PROXY"] = proxy
        env["NO_PROXY"] = "127.0.0.1,localhost"
    elif proxy == "":
        for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            env.pop(key, None)
        env["NO_PROXY"] = "*"
    return env


def verify(cwd: str, branch: str, *, remote: str = "origin", proxy: str | None = None) -> dict[str, Any]:
    """Compare local HEAD with the remote branch tip. The only honest success proof."""
    local = _git(["rev-parse", "HEAD"], cwd).stdout.strip()
    proc = _git(["ls-remote", remote, f"refs/heads/{branch}"], cwd, env=_env(proxy))
    remote_sha = ""
    if proc.returncode == 0 and proc.stdout.strip():
        remote_sha = proc.stdout.split()[0]
    return {
        "ok": bool(local) and local == remote_sha,
        "local": local,
        "remote": remote_sha,
        "branch": branch,
        "stderr": proc.stderr.strip()[-400:],
    }


def push(
    cwd: str | Path,
    *,
    branch: str | None = None,
    remote: str = "origin",
    proxy: str | None = None,
    attempts: int = 3,
    backoff_s: float = 2.0,
    outbox: str | Path = ".handover/outbox",
) -> dict[str, Any]:
    cwd = str(cwd)
    branch = branch or _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd).stdout.strip()
    sha = _git(["rev-parse", "HEAD"], cwd).stdout.strip()
    last: dict[str, Any] = {}
    for attempt in range(1, max(1, attempts) + 1):
        proc = _git(
            ["push", remote, f"HEAD:refs/heads/{branch}"],
            cwd,
            env=_env(proxy),
            timeout=180,
        )
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode == 0:
            proof = verify(cwd, branch, remote=remote, proxy=proxy)
            if proof["ok"]:
                return {"ok": True, "branch": branch, "sha": sha, "attempt": attempt, "proof": proof}
            last = {"ok": False, "class": UNKNOWN, "detail": "push returned 0 but ref mismatch", "proof": proof}
        else:
            last = {"ok": False, "class": classify(text), "detail": text.strip()[-600:], "attempt": attempt}
        if last.get("class") in (AUTH, PROTECTED, CONFIG):
            break  # retrying will not fix a credential, a branch policy, or a bad remote URL
        if attempt < attempts:
            time.sleep(backoff_s * attempt)
    job = {
        "at": time.time(),
        "sha": sha,
        "branch": branch,
        "class": last.get("class", UNKNOWN),
        "detail": last.get("detail", ""),
        "attempts": attempts,
    }
    out_dir = Path(cwd) / outbox
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{int(time.time())}_{sha[:8]}.json"
    path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {**last, "ok": False, "outbox": str(path)}


def retry_outbox(
    cwd: str | Path,
    *,
    remote: str = "origin",
    proxy: str | None = None,
    outbox: str | Path = ".handover/outbox",
) -> list[dict[str, Any]]:
    """Retry every pending push job. Successful jobs are removed from the outbox."""
    cwd = str(cwd)
    out_dir = Path(cwd) / outbox
    results: list[dict[str, Any]] = []
    if not out_dir.exists():
        return results
    for path in sorted(out_dir.glob("*.json")):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        res = push(cwd, branch=job.get("branch"), remote=remote, proxy=proxy, attempts=1, outbox=outbox)
        results.append({"file": path.name, "ok": res["ok"], "class": res.get("class", "")})
        if res["ok"]:
            try:
                path.unlink()
            except OSError:
                pass
    return results
