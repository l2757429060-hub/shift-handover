# agent-handover

![tests](https://github.com/l2757429060-hub/agent-handover/actions/workflows/ci.yml/badge.svg)

English | [中文](README.zh-CN.md)

**Run agent teams as shifts, not one-off sessions.**

A small, dependency-free toolkit for running teams of AI agents as *shifts*: a durable task queue with leases, handover capsules that survive context resets, a two-stream audit trail, a cross-process repo write lock, channel routing with cooldowns, and a push guard that refuses to report success it cannot prove.

```
pip install -e .
python examples/demo.py
```

Python 3.10+, no third-party dependencies, MIT.

---

## Why this exists

The hard part of multi-agent systems is not "letting a model call tools". It is what happens **at process boundaries**, and almost every framework leaves that to you:

| Failure | What it looks like | What it costs |
|---|---|---|
| **Amnesia** | The context is compacted, the process restarts, another agent takes over — nobody knows what the last shift did or what should happen next | Redone work, or skipped verification |
| **Collisions** | Two agents edit the same repo/file at once; the later write silently wins | Lost code with no attribution |
| **Fake success** | Network blip, expired token, protected branch — the agent still reports "pushed" | You think it is backed up; it is not. Or retries burn the quota |

Most agent frameworks orchestrate *inside* a session. This library handles *between* sessions: how work is handed over, how concurrent writers avoid stepping on each other, and how failures leave a trace.

## Handoff vs handover

In agent-land, **handoff** usually means "transfer control from one agent to another *within a run*" (the OpenAI Agents SDK sense). This project is about a different thing: **handover between shifts** — the previous process died, the context was compacted, someone else is picking up, and the work must continue.

**Handover** is an old word in hospitals, factories, and on-call rotations: shift handover. Every module here is built around that metaphor:

- `queue` is the roster: who picks up which job, when;
- `worklog` is the handover note: where the last shift stopped, where the next one starts;
- `journal` is the duty log: who did what, when;
- `locks` enforce "one writer at a time";
- `pushguard` is the sign-off: the work counts as handed over only when it is verifiably done.

> **A handoff transfers control. A handover transfers responsibility.**

## What you get

| Module | Role | Key design |
|---|---|---|
| `handover.queue` | SQLite task queue | atomic claim via `BEGIN IMMEDIATE`; lease expiry returns orphaned work; attempts increment *on claim* so a worker-killing task cannot retry forever |
| `handover.worklog` | handover capsule (JSON + Markdown) | `checkpoint` requires "what was done + at least one next action"; rendering keeps the head and a hard tail (next actions, rules, full log path) under any budget |
| `handover.journal` | two-stream audit | `journal.jsonl` for machines, `events.log` for humans; single `os.write` append; `health()` separates bad lines from event lines |
| `handover.locks` | cross-process repo lock | `O_CREAT\|O_EXCL`; records holder/pid/token/acquired_at; stale reclaim is written to history, never silent; release checks the token |
| `handover.channels` | channel scoring and cooldown | channel = platform + account + device (rate limits are often device/IP scoped); Laplace-smoothed success rate; cooldown, daily quota, failure streak |
| `handover.scheduler` | shift supervisor | N slots in parallel; persisted daily budget; `drain` writes a stop file instead of SIGKILL; capsule is written to a prompt file and exported before the child runs |
| `handover.pushguard` | push guard | classifies `AUTH / PROTECTED / REJECTED / NETWORK_DOWN / CONFIG`; failures go to an outbox; success requires `remote ref == local HEAD` via `ls-remote` |

## 60-second quickstart

```bash
# 1. initialise state
handover init

# 2. enqueue a task (argv form, no shell)
handover add "run tests" -- python -m pytest -q

# 3. run a shift (2 slots, at most 40 tasks per day)
handover run --max-parallel 2 --max-per-day 40

# 4. inspect
handover list
handover stats
handover journal tail -n 20
```

To make the next agent remember where the last one stopped, write a capsule before the task starts:

```bash
handover worklog open t-abc --goal "finish the lease tests" --accept "pytest green"
handover worklog checkpoint t-abc --phase build \
  --did "wrote claim/reclaim cases" \
  --next "run pytest" --next "fix failures" \
  --file handover/queue.py
handover worklog capsule t-abc        # feed this to the next agent's prompt
```

Or in Python:

```python
from handover import Queue, Scheduler, SchedulerConfig

q = Queue(".handover/queue.db")
q.add("build", ["python", "-m", "pytest"])
Scheduler(q, config=SchedulerConfig(max_parallel=2)).run()
```

## Guarantees and non-guarantees

**Guarantees**

- *At-least-once*: expired leases and dead workers return tasks to the pool.
- *Bounded attempts*: each claim consumes one; `fail(retry=False)` stops burning quota on a hopeless task.
- *Append-only audit*: logs are appended, never rewritten; bad lines are counted, not fatal.
- *Drain, not kill*: stopping is a file, so running work finishes instead of leaving half-written output everywhere.
- *Verifiable push*: `ok=True` only when the remote ref matches local HEAD.

**Non-guarantees**

- *Exactly-once*: not attempted, not pretended. Bring an idempotency key (the task id works).
- *Distributed*: single-machine SQLite is a deliberate boundary; swap the backend for Postgres/Redis if you need more.
- *Security isolation*: no sandbox, no permissions beyond quotas; that is your layer.

## Layout

```
handover/
  queue.py       SQLite queue: claim / heartbeat / complete / fail / reclaim
  worklog.py     handover capsule: open / checkpoint / capsule / brief / timeline
  journal.py     two-stream log: append / tail / find / health
  locks.py       repo write lock: acquire / release / stale reclaim
  channels.py    channel routing: select / report / cooldown / quota
  scheduler.py   shift supervisor: slots / budget / drain / capsule injection
  pushguard.py   push guard: classify / push / verify / outbox
  cli.py         command line entry
```

State lives in `.handover/`:

```
.handover/
  queue.db               task queue (WAL)
  journal.jsonl          machine-readable audit stream
  events.log             human-readable events (EVT=...)
  worklog/<task>.json    handover record (structured)
  worklog/<task>.md      handover record (human)
  prompts/<task>.md      capsule injected into the agent
  logs/<task>.log        child process output
  scheduler_state.json   slots and daily counter
  stop                   drain flag
  channels.json          channel registry
  repo.lock              repo write lock
  outbox/                failed pushes awaiting retry
```

## What it is not

- Not an LLM framework: no model calls, no prompt management, no tool schemas.
- Not a workflow DSL: no DAG, no visual builder; a task is a command.
- Not a Celery/Temporal replacement: no broker, no distributed transactions.
- No UI: CLI and readable files only.

It does one thing: **make a team of agents that forgets, collides, and misreports work like a crew that actually has a shift handover procedure.**

## How it relates to other tools

| Tool | What it handles | The gap it leaves |
|---|---|---|
| LangGraph / AutoGen | multi-agent messaging and graph orchestration inside a session | cross-session handover, concurrent write conflicts, proof of success |
| Claude Agent SDK / Codex CLI | tool loop and permissions for a single agent | queue, leases, audit, shift budget |
| Celery / RQ | generic background jobs | no handover semantics, no capsule, no push verification |
| Temporal | durable workflows | heavy, server-based, built for business transactions rather than agent shifts |

They compose: LangGraph for collaboration inside a session, handover for the queue and the handover between sessions.

## Origin

This code was extracted and generalised from a private production system that ran multi-agent shifts for months: 900+ commits, ~48k lines of code, 20k+ scheduling audit events. The extraction deliberately removed the business coupling (market data, stock selection, trading windows), the Windows-single-machine paths, and the private account system, keeping only the collaboration skeleton.

What survived are constraints beaten into shape by real incidents: leases that can actually be reclaimed, checkpoints that must state the next action, logs that can explain why "786 bad lines" were really just two encodings in one file, and a push that is verified rather than believed.

## Roadmap

- [ ] Postgres backend (multi-machine)
- [ ] Task dependencies (`depends_on`, across lanes)
- [ ] `handover report`: turn the journal into a shift report
- [ ] Webhook / Feishu notification adapters
- [ ] Pluggable agent runners (today only subprocess commands)

## License

MIT. See [LICENSE](LICENSE).
