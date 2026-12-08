# agent-handover

![tests](https://github.com/l2757429060-hub/agent-handover/actions/workflows/ci.yml/badge.svg)

**把 agent 团队当班组来管：排班、交接、写锁、审计、交班验收。**

A small, dependency-free toolkit for running teams of AI agents as *shifts*: durable task queues with leases, handover capsules that survive context resets, a two-stream audit trail, a cross-process repo write lock, channel routing with cooldowns, and a push guard that refuses to report success it cannot prove.

```
pip install -e .
python examples/demo.py
```

Python 3.10+，零第三方依赖，MIT。

---

## 为什么会有这个东西

多 agent 系统真正难的不是"让模型调用工具"，而是下面三件事，而它们都在**进程边界**上发生：

| 失败模式 | 现场表现 | 代价 |
|---|---|---|
| **失忆** | 上下文被压缩、进程重启、换了一个 agent 接手，上一班干了什么、下一步做什么全没了 | 重做已完成的工作，或者跳过关键校验 |
| **撞车** | 两个 agent 同时改同一个仓库/文件，后写的覆盖先写的 | 静默丢代码，且很难归因 |
| **假成功** | 网络抖动、token 过期、分支保护，agent 仍然报告"已推送" | 以为上云了，其实没有；或者重试到额度烧光 |

主流 agent 框架解决的是"一次会话内怎么编排"；这里解决的是"会话之间怎么交接、并发怎么不互相踩、失败怎么留痕"。两者不冲突，可以叠加使用。

## 为什么叫 handover，而不是 handoff

在 agent 语境里，**handoff** 通常指"一次运行内，把控制权从一个 agent 转给另一个"（OpenAI Agents SDK 等用的就是这个语义）。而这个库处理的是另一件事：**班次之间的交接**——上一个进程死了、上下文被压缩了、换人接手了，工作还要继续。

**Handover** 是医院、工厂、运维值班里本来就有的词：交接班。本项目所有设计都围绕这个词展开：

- `queue` 是排班表：谁在什么时候接哪一单；
- `worklog` 是交接记录：上一班做到哪、下一班从哪开始；
- `journal` 是值班日志：谁在什么时候做了什么；
- `locks` 是"同一时刻只能有一个人写"；
- `pushguard` 是交班验收：活必须真的干完、真的上云，才算交班。

一句话：

> **Handoff 转交控制权；Handover 转交责任。**

## 它提供什么

| 模块 | 作用 | 关键设计 |
|---|---|---|
| `handover.queue` | SQLite 任务队列 | `BEGIN IMMEDIATE` 原子抢占；租约到期自动回收；attempts 在抢占时递增（worker 被杀也算一次），防"必杀任务"无限重试 |
| `handover.worklog` | 交接胶囊（JSON + Markdown 双份） | `checkpoint` 强制要求"做了什么 + 至少一条下一步"；渲染时硬保留尾部（下一动作、铁律、完整账路径），预算再紧也不截断 |
| `handover.journal` | 双流审计日志 | `journal.jsonl` 给机器，`events.log` 给人；单次 `os.write` 追加，不撕行；`health` 报告坏行 |
| `handover.locks` | 跨进程仓库写锁 | `O_CREAT\|O_EXCL`；记录 by/pid/token/acquired_at；回收过期锁写 history，不静默删除；release 校验 token |
| `handover.channels` | 通道打分与熔断 | 通道 = platform + account + device（限流常是设备/IP 级）；Laplace 平滑成功率；冷却、日配额、连续失败惩罚 |
| `handover.scheduler` | 班次调度器 | N 槽并行；每日预算持久化；`drain` 写 stop 文件而不是 SIGKILL；执行前把胶囊写进 prompt 文件并注入环境变量 |
| `handover.pushguard` | 推送守卫 | 失败分类 `AUTH/PROTECTED/REJECTED/NETWORK_DOWN`；失败进 outbox 不丢；成功必须用 `ls-remote` 与本地 HEAD 比对才算数 |

## 60 秒上手

```bash
# 1. 初始化
handover init

# 2. 排一个任务（argv 形式，不经过 shell）
handover add "跑测试" -- python -m pytest -q

# 3. 开一班（2 个槽位，每天最多 40 个任务）
handover run --max-parallel 2 --max-per-day 40

# 4. 看账
handover list
handover stats
handover journal tail -n 20
```

想让 agent 接手时"不失忆"，就在任务开始前写一张胶囊：

```bash
handover worklog open t-abc --goal "把 queue 的租约测试补全" --accept "pytest 全绿"
handover worklog checkpoint t-abc --phase build \
  --did "写了 claim/reclaim 的用例" \
  --next "跑 pytest" --next "修失败用例" \
  --file handover/queue.py
handover worklog capsule t-abc        # 直接喂给下一个 agent 的 prompt
```

Python API 同样简单：

```python
from handover import Queue, Scheduler, SchedulerConfig

q = Queue(".handover/queue.db")
q.add("build", ["python", "-m", "pytest"])
Scheduler(q, config=SchedulerConfig(max_parallel=2)).run()
```

## 保证与不保证

**保证**

- *At-least-once*：租约到期或进程死亡后任务回到池子，至少被执行一次。
- *Attempts 有上限*：worker 每次抢占都消耗一次尝试；`fail(retry=False)` 可以显式止损。
- *审计 append-only*：日志只追加，不改写；坏行单独统计，不阻塞读取。
- *Drain 不杀进程*：停止信号是文件，正在跑的任务跑完再退，避免"停止"等于"到处半成品"。
- *推送可验证*：只有 `remote ref == local HEAD` 才返回 `ok=True`。

**不保证**

- *Exactly-once*：做不到，也不假装做得到。需要幂等的任务请自带幂等键（任务 id 可直接用作键）。
- *分布式*：单机 SQLite 是刻意的边界。多机场景请换 Postgres/Redis 实现同一接口。
- *安全隔离*：不提供沙箱、权限、配额审计之外的任何安全能力。

## 结构

```
handover/
  queue.py       SQLite 队列：claim / heartbeat / complete / fail / reclaim
  worklog.py     交接胶囊：open / checkpoint / capsule / brief / timeline
  journal.py     双流日志：append / tail / find / health
  locks.py       仓库写锁：acquire / release / stale 回收
  channels.py    通道路由：select / report / 冷却 / 配额
  scheduler.py   班次调度：slots / budget / drain / 胶囊注入
  pushguard.py   推送守卫：classify / push / verify / outbox
  cli.py         命令行入口
```

状态目录默认 `.handover/`：

```
.handover/
  queue.db              任务队列（WAL）
  journal.jsonl         机器可读审计流
  events.log            人读事件流（EVT=...）
  worklog/<task>.json   交接账（结构化）
  worklog/<task>.md     交接账（人读）
  prompts/<task>.md     注入给 agent 的胶囊
  logs/<task>.log       子进程输出
  scheduler_state.json  槽位与当日计数
  stop                  drain 标志
  channels.json         通道注册表
  repo.lock             仓库写锁
  outbox/               推送失败待重试
```

## 它不是什么

- 不是 LLM 框架：不封装模型调用、不做 prompt 管理、不管 tool schema。
- 不是工作流 DSL：没有 DAG、没有可视化编排；任务就是一条命令。
- 不是 Celery/Temporal 的替代品：没有 broker、没有分布式事务、没有重试退避策略库。
- 没有 UI：只有 CLI 和可读的文件。

它只做一件事：**让一支会失忆、会并发、会误报成功的 agent 队伍，像一支有交接班制度的班组那样工作。**

## 和其他方案的关系

| 方案 | 它管什么 | 缺口 |
|---|---|---|
| LangGraph / AutoGen | 一次会话内的多 agent 消息与图编排 | 跨会话交接、并发写冲突、误报成功的验证 |
| Claude Agent SDK / Codex CLI | 单个 agent 的工具循环与权限 | 队列、租约、审计、班次预算 |
| Celery / RQ | 通用后台任务 | 不懂 agent 的交接语义，没有胶囊，没有推送验证 |
| Temporal | 持久化工作流 | 重，需要服务端；面向业务事务而非 agent 班次 |

可以叠加：用 LangGraph 管会话内协作，用 handover 管会话之间的队列与交接。

## 来源

这套代码从一套私有生产系统里抽出并做了通用化：那套系统跑了数月、900+ 次提交、4.8 万行代码、2 万+ 条调度审计。抽取时刻意去掉了业务耦合（行情、选股、交易窗口）、Windows 单机路径和私有账号体系，只保留与业务无关的协作骨架。

保留的是被真实事故打出来的约束：租约必须能回收、checkpoint 必须写下一步、日志必须能解释"786 行坏行其实只是两种编码混写"、推送必须验证而不是相信返回值。

## Roadmap

- [ ] Postgres 后端（多机）
- [ ] 任务依赖（`depends_on`，含跨 lane）
- [ ] `handover report`：把 journal 生成班次周报
- [ ] Webhook / 飞书通知适配器
- [ ] 可插拔的 agent runner（现在只支持子进程命令）

## License

MIT. See [LICENSE](LICENSE).
