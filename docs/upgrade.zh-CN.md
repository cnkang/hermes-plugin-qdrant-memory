> **版本边界：**本页描述已发布的 Runtime 0.8.1。Runtime 0.7.2 开始将升级 plan 绑定到
> 本地 Ledger 写入水位；Runtime 0.7.3 及更高版本还会验证恢复检查点。已发布的 Runtime 0.7.1 wheel 不包含这些护栏。使用 0.7.1 时请遵循
> [已发布 0.7.1 升级指南](upgrade-0.7.1.zh-CN.md)。

# 用 upgrade 命令纳管 Qdrant 策略

0.9.0 尚在验证中。升级前请阅读[候选版兼容性与回滚说明](releases/0.9.0.md)。

upgrade 命令把过去隐含的三件事分开：

- 由 profile 配置推导的**目标**策略；
- 该 destination 已验收的**有效**策略；
- 集合的**实际**状态，包括 payload 索引。

`upgrade plan` 读取 destination 并保存一份 plan，`upgrade apply` 在 writer lease 内
执行它，`upgrade resume` 续跑中断的 plan，`upgrade status` 只读已保存的 plan。

## 更新已安装的软件包

先停止写入者并进行[一致的备份](operations.md#backup-and-restore)。
Hermes 用户运行 `hermes plugins check-updates`，再运行
`hermes plugins update qdrant-memory`，以跟随官方 Catalog 固定的版本。
Runtime 0.8.1 需要 Hermes 1.0.1 或更高版本。独立使用时，在专用环境中安装
`hermes-plugin-qdrant-memory[mcp]==0.8.1`。
通用 MCP 发行包 0.4.0 仍固定使用 Runtime 0.8.0；参见
[各发行渠道版本](distribution-versions.md)。

更新软件包本身不要求纳管新的存储策略。先检查目的地，仅在现有目的地需要显式纳管策略时
使用下面的命令。

## 开始之前

1. 停掉所有会写该 profile 的 Hermes gateway、provider worker 与 MCP server。
   远端 destination 还要停掉其他 Owner、设备与可写同一集合的凭据。
2. 确认 profile 配置、集合名与 embedding pipeline。原地升级三者都不变。
   fingerprint 不同是 blocker，不是迁移。
3. 保留当前 Runtime 版本，便于应用回退。

## Plan

```sh
qdrant-memory --home /path/to/profile upgrade plan
```

结果字段：

| 字段 | 含义 |
| --- | --- |
| `plan_id` | `apply` 与 `resume` 必须引用的标识 |
| `source_policy.status` | `missing`、`accepted`、`pending` 或 `corrupt` |
| `source_policy.effective` | 有效策略；无记录时为 `legacy` |
| `target` | 目标策略，含索引策略版本 |
| `indexes.status` | `equivalent`、`missing`、`conflict` 或 `not_applicable` |
| `indexes.entries` | 逐字段的期望与实际索引类型 |
| `indexes.extra` | 策略之外的索引，只报告并保留 |
| `checkpoint` | 记忆条数、identity sentinel 与向量 schema |
| `backend_version` | `server-info`、`embedded-engine` 或 `unavailable` |
| `blockers` | 使该 destination 不可升级的条件 |
| `warnings` | 需复核但不阻塞的条件 |

`plan` 只在 profile 内写入 plan 记录。它不写 Ledger、不建索引、不跑恢复、不改配置、
不下载模型。加 `--dry-run` 可只读取结果而不保存。

已经开始、且尚未到达 `ready` 的 plan 会保留阶段、失败原因、步骤记录和恢复点。
普通 `plan` 只报告这条记录、它的 `plan_id` 和下一条命令，不会覆盖它。请续跑该 plan。
若 plan 确实过期、无法继续，使用 `upgrade plan --replace`。替换会先归档旧 plan 及其
备份引用，再保存新 plan。不要手动删除控制面文件。

Embedded destination 需要独占本地存储。其他 writer 持有 lease 时命令以
`writer_busy` 停止，且不产生任何状态变更。

## Apply

```sh
qdrant-memory --home /path/to/profile upgrade apply --plan PLAN_ID
```

Embedded 不需要额外开关。writer lease 就是隔离边界，本地恢复点自动创建。

远端必须同时给出两个开关：

```sh
qdrant-memory --home /path/to/profile upgrade apply --plan PLAN_ID \
  --confirm-writers-isolated --accept-operator-backup
```

`--confirm-writers-isolated` 表示该 destination 的其他 writer 已全部停止。
`--accept-operator-backup` 表示你已在同一停写检查点取得服务商侧快照。
Runtime 不持有 Qdrant 管理备份权限，也不会静默跳过恢复点。

已登记受保护的 destination 还要用其他维护命令同样的 `--policy` 传入策略文件。

### 步骤

| 步骤 | 作用 |
| --- | --- |
| `backup` | Embedded：复制已关闭的存储、Ledger 与策略记录，再重新打开副本核对。远端：记录操作者声明 |
| `indexes` | 创建缺失的受管索引，然后重读 schema |
| `verify` | 重读索引、identity、点数，并用真实数据跑一次 scope 过滤 |
| `activate` | 以新 generation 写入有效策略 |

每一步幂等。步骤成功但记录未写就崩溃时，`resume` 会检测到已完成，而不是重复执行。
若 embedded 备份副本已存在、但步骤记录丢失，`resume` 会按计划的点数核验该副本并
沿用已有路径，不会创建第二个恢复点。

`apply` 与 `resume` 先取得 writer lease，再重新读取已保存的 plan。若取锁期间另一轮
替换了 plan，旧 plan 会被拒绝，新记录不会被覆盖。对已完成的 plan 重复执行只报告
`already_applied`，不会新增备份或策略 generation。

## Resume

```sh
qdrant-memory --home /path/to/profile upgrade resume --plan PLAN_ID
```

`resume` 接受与 `apply` 相同的开关。它会用当前 profile 重新校验已保存的 plan。
配置、集合、destination 或点数变化都视为过期 plan。使用 `upgrade plan --replace`
保留旧恢复记录后重新 plan，不要强行沿用。

plan 在 writer lease 内创建时还会记录本地 Ledger 写入水位。`apply` 或 `resume`
改动任何数据前，会取得同一把 lease 并把当前水位与该记录比较。

- 若 plan 之后没有本地 Runtime 写入提交，resume 沿用同一 plan ID 与原备份。
  已完成的 resume 重复执行不会新增备份，也不会增加策略 generation。
- 已完成的 destination reset 会推进水位中记录的 Ledger generation；即使之后
  rowid 数值重复，reset 之前的 plan 也会过期。
- 若 plan 之后有本地 Runtime 写入提交，或保存的 plan 没有水位，则 plan 过期。
  保持 writer 隔离，运行 `upgrade plan --replace`，在新的停写边界重新取备份，
  再 apply。旧 plan 及其备份引用会归档。不要把旧备份当作新检查点，也不要修改
  或删除旧备份。
- `status` 等只读访问不改变水位；本地 Runtime 写入会改变。水位一致不代表每条
  payload 逐字节未变，只代表该 profile 的本地写入 Ledger 没有前进。外部 writer、
  另一台主机或 Cloud 凭据仍可能在不触碰本地 Ledger 的情况下写入。

resume 成功不能证明停写边界全程未破。若无法确认所有 writer 都已停止，应替换
plan，不要 resume。Cloud 与 Server 目标要在新的停写边界通过服务商重新取备份。

取得 lease 后，`apply` 与 `resume` 会读取 Shared Owner 状态。已落盘、但关联事件
尚未到达终态的生命周期回执会阻止该轮操作；未完成的 shared request 同样阻止。
先完成既有 Owner 恢复流程：重启 Owner，让其生命周期恢复把已准入的计划重新入队。
若事件已终态失败，先停止 Owner，对其 profile 运行运维 `retry`，再重启。维护命令
不会自动清理回执、重新提取或重放待处理事件。恢复完成后，原 plan 仍有效则 resume；
已过期则使用 `upgrade plan --replace`。

## 恢复检查点验证

发布或复用 embedded 检查点前，Runtime 会按已保存 plan 验证 Qdrant point count 和
embedding fingerprint，并验证检查点 Ledger 的私有副本及其本地写入水位。即使 point ID
和 point count 不变，已提交更新仍会使 plan 过期；已完成的 destination reset 会推进
reset epoch，即使之后 row ID 重复也一样。

损坏的 Ledger 数据、无效 recovery marker 或不匹配的检查点元数据不会被接受。若在 profile
文件系统创建私有验证副本时空间不足，操作会停止并保留可恢复检查点供重试。释放空间后用
同一 plan 重试。不要编辑 marker，或仅为绕过验证错误而替换 plan。

对于 Qdrant Server 和 Cloud，本地 Ledger 水位无法观察外部 writer。请停止或隔离它们，并在
新的停写边界通过服务商创建快照。`WriterLease` 只协调同一 profile 和 destination 中会配合的
本地 writer。

## Status

```sh
qdrant-memory --home /path/to/profile upgrade status
```

`status` 只读控制面，不打开 destination，因此服务不可达时也能安全查看。
`unplanned` 表示没有 plan；`planned` 表示可 apply；`applying`、`verifying` 表示中途停止；
`failed` 附带脱敏的失败类型；`ready` 表示有效策略已提交。`backup_path` 报告仍被记录的
恢复点，`plan_stale` 报告已保存的 plan 是否仍匹配当前 profile；`plan_stale_reason`
为 `destination`、`write_since_plan` 或 `no_watermark`；`write_watermark` 报告当前
本地 Ledger 边界的 `max_rowid`、已提交数量和 reset epoch；`next` 区分 apply、
resume 与 `plan --replace`。

## Blocker 对照

| 代码 | 处置 |
| --- | --- |
| `not_initialized` | 先跑正常 `init`。升级从不创建集合 |
| `fingerprint_mismatch` | 保留当前环境，导出后在新 profile 与新集合重嵌入 |
| `dimension_mismatch`、`distance_mismatch`、`vector_datatype` | 不是原地升级，改用兼容集合 |
| `identity_missing` | 集合无可信 fingerprint，不要原地纳管 |
| `index_conflict` | 核对字段类型。Runtime 从不删除或重建冲突索引 |
| `pending_operations`、`failed_operations`、`failed_events`、`quarantined_events` | 先用既有恢复路径处理。失败本地写入可能已到达 destination |
| `reset_intent`、`scope_delete_intent`、`shared_pending` | 先恢复或解除这些破坏性意图 |
| `shared_owner_receipt` | 重启 Owner，让其生命周期恢复把已准入的计划重新入队。事件已终态失败时，先运行运维 `retry` 再重启。不要手动清理回执 |
| `plan_stale` | 本地写入越过已保存的停写边界，或 plan 没有水位。保持 writer 隔离，运行 `upgrade plan --replace`，重新取备份后再 apply。不要复用旧恢复点 |
| `backend_unreachable` | 修好连通性与权限后重新 plan |
| `policy_corrupt` | 策略记录不可读，先人工检查再 apply |

## 回退边界

- **应用回退**支持：重装上一版 Runtime。
- **存储降级**不支持：不要用旧 Server 或旧 embedded 客户端打开新版写过的数据。
- **按时间点恢复**支持：使用恢复点，该点之后的写入会丢弃。
- **切回旧 writer** 不是回退：新写入落在旧 writer 之后，旧 writer 看不到它们。

## Lease 覆盖不到的部分

`WriterLease` 只排除同一 profile、同一 destination 的本地协作 writer。
它不阻断另一台机器上的进程、不协作的旧客户端，或用其他凭据写同一 Cloud 集合的进程。
因此远端 apply 必须显式确认隔离。
