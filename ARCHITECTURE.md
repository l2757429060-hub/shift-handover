# 架构与设计取舍

## 分层

```
┌────────────────────────────────────────────────────────────┐
│ CLI (handover)  ·  Python API                                │
├────────────────────────────────────────────────────────────┤
│ Scheduler     槽位 / 预算 / drain / 胶囊注入 / 子进程执行      │
├───────────────┬───────────────┬────────────────────────────┤
│ Queue         │ Worklog       │ ChannelRegistry            │
│ 任务与租约     │ 交接账         │ 通道打分与熔断               │
├───────────────┴───────────────┴────────────────────────────┤
│ Journal（append-only） · RepoLock（单写者） · PushGuard      │
├────────────────────────────────────────────────────────────┤
│ 文件系统 + SQLite(WAL) + git                                │
└────────────────────────────────────────────────────────────┘
```

没有消息队列、没有中心服务、没有网络协议。所有状态都在磁盘上，任何进程随时可以死，重启后靠 `reconcile()` 恢复。

## 任务状态机

```
            add
             │
             ▼
        ┌─────────┐  claim (attempts+1)   ┌────────────┐
        │ pending │ ────────────────────► │ in_progress│
        └─────────┘                       └────────────┘
             ▲                               │  │  │
             │ release (不消耗预算)           │  │  └──────────► dropped
             ├───────────────────────────────┘  │
             │                                  │ complete
             │ fail(retry=True)                 ▼
             │ 且 attempts<max                 done
             └──────────────┐
                            │ fail(retry=False) 或 attempts>=max
                            ▼
                         failed
```

关键不变量：

1. **一个任务同一时刻最多被一个 worker 持有**（`BEGIN IMMEDIATE` + 单行更新）。
2. **attempts 只在 claim 时增加**：worker 被杀不会"免费"重试；这是防"必杀任务"的唯一办法。
3. **租约是唯一的死亡检测**：不依赖心跳（心跳只是延长租约的优化）。`reclaim_expired` 是恢复入口。
4. **完成与失败都清空 claimer**：不存在"已完成但仍被持有"的中间态。

## 交接胶囊

`worklog/<task>.json` 保存完整历史（最多 60 段），`capsule()` 按字符预算渲染成 prompt：

```
【handover capsule v1 | task-id】
Title / Goal / Acceptance
Status | phase | shift
Base commit | HEAD | dirty files
Previous shift (time, platform): did ...
Files actually touched / Tests evidence
Next actions (1..n)
Rules
Full log: <path>
```

渲染策略是"头 + 硬尾"：

- 头部（目标、验收、状态、基线）永远保留；
- 尾部（下一步、铁律、完整账路径）永远保留；
- 中间证据（动过哪些文件、测试输出）按预算裁剪，先丢最旧的。

原因很实际：上下文快满时，模型最需要的不是"上一班改过哪些文件"，而是"下一步做什么、别踩哪条线、完整账在哪"。

`checkpoint` 的契约是硬性的：`did` 非空，且 `next_actions` 至少一条。没有下一步的交接账等于没交接。

## 双流日志

```
journal.jsonl   {"ts": "...", "action": "claim", "actor": "...", "task": "...", "detail": "..."}
events.log      2026-... EVT=claim ACTOR=... TASK=... DETAIL=...
```

两个流分开写，而不是一个文件两种格式。原系统曾把两种编码混在同一个 `journal.jsonl` 里，产生 786 行"坏行"；`health()` 因此把"坏行数"和"事件行数"分开报告，让"日志损坏"和"格式演进"可以被区分。

写入用单次 `os.write` 追加；在 POSIX 上单次 write 对同一文件描述符是原子的，不会半行。轮转按大小切分，读取跨文件。

## 仓库写锁协议

```
acquire:
  O_CREAT|O_EXCL 创建 repo.lock，内容 {by, pid, token, acquired_at}
  失败 → 读现有锁 → 判 stale → 回收（写 history）→ 重试
release:
  读锁 → token 不匹配则拒绝 → unlink
```

stale 判定：

- POSIX：`os.kill(pid, 0)` 判进程是否存活；
- Windows：没有可靠的跨用户进程探测，只按"持锁时长 > stale_s"判定，并在文档里明说这个弱点。

回收不静默：每次 stale 回收写 `repo.lock.history.jsonl`，保留"谁在什么时候被判定为死锁"。

## 调度循环

```
reconcile()                      # 清理死槽位 + 回收过期租约
loop:
  if stop file: 不再 claim; 等 running == 0 后退出
  while running < max_parallel and budget_left:
      task = queue.claim(slot, lease)
      if not task: break
      write capsule → prompts/<id>.md
      spawn child with handover_TASK / handover_SLOT / handover_CAPSULE
  sleep(poll)
```

三个刻意的选择：

- **先写胶囊再起进程**：agent 的第一条上下文不是"你记得吗"，而是"读这个文件"。
- **drain 用文件而不是信号**：信号会打断正在写文件的子进程，留下半成品；文件让当前任务自然结束。
- **预算按天持久化**：重启不清零，否则"重启大法"会把日额度刷成无限。

## 为什么是 SQLite，而不是 Redis/Postgres

- 零依赖：用户 `pip install` 之后就能跑，不需要额外服务。
- WAL 下单文件足以支撑几十个并发 worker；`BEGIN IMMEDIATE` 提供跨进程互斥。
- 所有状态可见、可备份、可 `sqlite3` 直接查——这对"事故后复盘"比吞吐更重要。

代价：不能多机。多机是明确的 roadmap，不是隐藏的假设。

## 为什么不用任何 agent 框架

因为这一层的价值恰恰在框架之外：进程会死、上下文会丢、网络会断、git 会拒绝。框架管的是"模型怎么想"，这里管的是"想完之后谁来接着干、干到哪了、有没有真的干成"。

## 扩展点

| 想换什么 | 改哪里 |
|---|---|
| 队列后端 | 实现 `Queue` 同名接口（claim/complete/fail/reclaim/stats） |
| 执行器 | `Scheduler._run_task`：现在只支持 argv 或 shell 子进程 |
| 通道来源 | `ChannelRegistry.add()` 的来源可以是任意平台账号池 |
| 通知 | 订阅 `Journal` 记录，加一个 tail-follow 进程即可 |
| 胶囊格式 | `Worklog.capsule()` 的渲染函数，数据结构不变 |
