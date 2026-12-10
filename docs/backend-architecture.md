# 项目 B 后端架构

本文记录阶段二验收基线 `63d6396` 中实际运行的架构，补充 README 的六层视图、请求时序与九个业务模块。基础设施目标规格中的租约、多实例调度和对象存储属于后续设计。 [README](../README.md) · [阶段二验收](stage2-integration-acceptance.md) · [基础设施目标规格](infrastructure-spec.md#目标架构图)

## 请求边界与服务生命周期

1. `examples/seven_dimensions/server.py` 在本机回环运行 Uvicorn。容器入口为 `uvicorn project_b.web:create_app --factory`，容器内部监听全地址，Compose 对宿主机只发布回环端口。
2. `create_app()` 用 FastAPI lifespan 建立 `WorkbenchServices`。服务先检查可选 PostgreSQL schema，再组装 `Backend` 和 `OnlineCenter`。关闭时先停止在线后台循环，再结束离线调度和 Worker，最后释放数据库连接池。
3. 中间件验证 `Host` 和可选 `Origin`，生成请求 ID，把业务异常、数据库错误和内部错误转成统一响应。Collector 额外校验 Agent 凭据，限制体积、关联和上传频率，缩减错误返回中的细节。
4. `versioned_api()` 读取并约束请求体，在线程池执行 `api.dispatch()`。各中心由独立模块处理，公共 API 分发器复用 Backend、在线仓储和 TraceStore。SSE 由独立 `run_events()` 路由处理。
5. `/health/live` 回应进程探测。`/health/ready` 检查 Backend 开放状态、可选 PostgreSQL 连接和 Alembic revision。工作台资产由同一个 FastAPI 应用提供。

```mermaid
flowchart TB
    Browser["浏览器 · app.js / 各中心脚本"] --> Middleware["FastAPI create_app · 请求上下文与同源校验"]
    SDK["SDK exporter · Agent 凭据"] --> Middleware
    Middleware -->|状态订阅| SSE["run_events · StreamingResponse"]
    Middleware -->|版本化请求| Versioned["versioned_api → run_in_threadpool"]
    Versioned --> Dispatch["api.dispatch"]
    Dispatch --> Backend["Backend · agents / catalog / case-center / runs"]
    Dispatch --> Trace["trace_api.route · TraceStore"]
    Dispatch --> Online["online_api.route · OnlineCenter"]
    Dispatch --> Feedback["evaluator_api / attribution_api / iteration_api"]
    Feedback --> Backend
    Feedback --> Online
    Backend --> Jobs["RunQueue / StageWorkers"]
    SSE -->|read_run_state| Backend
```

### 领域 API 速查

以下路径均带 `/api/v1` 前缀。表中的入口对应现代码；请求体、分页和错误细节见各契约文档。

| 领域 | 核心入口 | 主要实现与副作用 |
| --- | --- | --- |
| Agent 注册 | `POST /agents`、`POST /agents/{id}/versions` | `Backend.save_agent()` 和 `AgentRegistry` 校验并写配置版本与回执。 |
| Case 中心 | `POST /case-center/suites`、`POST /case-center/suites/{id}/versions/{version}/publish`、`PUT /case-center/candidates/{id}` | `CaseCenter` 写草稿、冻结版本、审核候选。历史 `/suites` 与 `/cases` 路由继续提供兼容数据操作。 |
| Run | `POST /runs`、`POST /case-center/runs`、`POST /runs/{id}/rescore` | `Backend.start()` / `Backend.rescore()` 创建新运行。Case 中心入口要求已发布 Suite。 |
| 运行状态与报告 | `GET /runs/{id}`、`GET /runs/{id}/events`、`GET /runs/{id}/report`、`GET /comparisons` | 读取进度、事件和报告。比较通过 `regression.compare_runs()` 计算可比性和差异。 |
| Trace | `POST /traces`、`GET /traces`、`GET /traces/{agent_id}/{trace_id}/spans` | `trace_api.route()` 鉴权并写入 SDK 证据；读取详情，可指定 `snapshot_id`。 |
| Evaluator | `POST /evaluator-center/versions`、`PATCH /evaluator-center/versions/{id}`、`POST /evaluator-center/versions/{id}/publish` | `EvaluatorCenter` 管理草稿、冻结和派生。 |
| 人工评测、校准 | `GET /evaluator-center/online-reviews`、`POST /evaluator-center/reviews`、`POST /evaluator-center/calibration/compare` | 读在线待办，保存人工结论，持久化校准结果和样本快照。 |
| 在线中心 | `GET /monitoring/dashboard`、`POST /sampling-policies`、`GET /online-evaluations`、`POST /patrol-plans/{id}/run` | 观测聚合、策略快照、在线评分和触发主动巡检。 |
| 归因 | `POST /attributions`、`POST /attributions/{id}/review`、`POST /attributions/{id}/case-candidate` | `AttributionCenter` 写归因、核对修订及证据、写候选来源。 |
| 迭代 | `POST /iterations`、`POST /iterations/{id}/candidate-rescore`、`POST /iterations/{id}/compare`、`POST /iterations/{id}/review`、`POST /iterations/{id}/release` | `IterationCenter` 登记方案、冻结比较、保存人工审核与显式发布。 |

离线 `POST /runs` 和 `POST /runs/{id}/rescore` 可以选用 `evaluator_version_id`。正常发起时使用已发布的独立 Evaluator，迭代的 `candidate-rescore` 可受控试评草稿。外部模式的 `environment_id` 用于比较时固定环境标识。在线策略在 `evaluator` 中引用 `suite_id`、`suite_version`、启用的 `case_id` 和可选 `evaluator_version_id`，在策略修订中存放实际标准。 [API 契约](api-contract.md) · [Evaluator](evaluator-center.md) · [迭代接口](iteration-center.md) · [归因接口](report-attribution-mvp.md)

## 离线调度与恢复

```mermaid
flowchart LR
    API["Backend.start / rescore"] --> Freeze["校验，构造执行输入和评分快照"]
    Freeze --> Create["store.create_run · 在临时目录写入后 rename"]
    Create --> Queue["RunQueue.pending / claim"]
    Queue --> Dispatch["Backend.dispatch · 两个调度槽"]
    Dispatch --> Execute["Execution Worker · execute_case（HTTP）"]
    Dispatch -->|已归一记录| Grade["Evaluation Worker · score_case"]
    Execute --> Persist["写 executions/，保存 Trace 快照引用"]
    Persist --> Grade
    Grade --> Result["逐轮落 cases/ 和 status.json"]
    Result --> Report["reports.build_report / render_report"]
    Report --> Done["run.completed · 提供 JSON 或 HTML"]
```

| 文件或目录 | 写入时机与职责 |
| --- | --- |
| `request.json` | 接单时保存幂等键、回执和非记录类参数，用于运行查阅与重启重载回执。 |
| `suite.json` | 接单时保存实际 Suite、用例版本和有效评分定义，用于工作和历史重评分。 |
| `source-records.json` / `records.json` | 保存原始输入及归一记录。HTTP 模式保存初始占位与最终归一结果，原始执行计划在 `job.json`。 |
| `job.json` | 持久化队列标记和格式版本，外部模式含执行计划。凭据由内存和环境读取。 |
| `status.json` | 权威运行状态、版本、进度和有界 SSE 日志。`RunQueue.claim()` 在副作用前写入 `running`。 |
| `executions/` / `external-tasks.json` | 外部执行逐轮落盘；异步提交得到任务 ID 后立即记下。 |
| `cases/` | 单轮检查、维度、证据及执行摘要。结果持久化后推进对应进度。 |
| `report.json` / `report.html` | 全部 Trial 处理结束后汇总并写入，随后更新 Run 完成态。 |

文件系统目录锁确保同一数据目录仅一个 Backend 进程写入，单文件更新使用同目录临时文件与原子替换。两个调度槽可分别等待执行或评分 Worker；对应线程池各一个线程。等待上限为 64 个 Run。一次 Run 内的轮次顺序推进。失败的外部 Trial 保留错误及已收集证据，Run 级错误进入 `failed`。HTTP Adapter 的 POST 只提交一次，轮询 GET 有有限重试。 [队列说明](job-queue.md)

恢复按领取状态选择。`recover_runs()` 从目录恢复接单回执，将已领取但未完成的运行与旧版未终止目录标为 `INTERRUPTED`，保留任务 ID 和已落盘的证据。可恢复的 `queued` 标记要求存在 `job.json` 且没有 `started_at`。`Backend.restore_job()` 校验 Agent、Judge 和原快照后重新建立上下文，无法恢复时保存 `JOB_CONTEXT_UNAVAILABLE`。收到外部任务 ID 只说明请求曾被接受，无法据此为写操作提供业务级恰好一次语义。

SSE `run_progress.event()` 在同一个状态文件中保存进度与递增游标（最近 128 条）。`run_events()` 按 `Last-Event-ID` 或 `after` 读取，过期游标返回 `progress.reset`，运行中间隔发送心跳，终态发送后结束。前端 `streamRun()` 与 `followRun()` 处理重连或状态轮询。 [运行进度契约](api-contract.md#实验进度与健康检查)

## 证据的两条写入路径

### 离线运行

- `TrialCapture.headers()` 预留每个 turn 的 Trace ID，发出 Run、Trial、Trace 关联头。异步 Agent 可以在接单端保存这些头，并在后台执行时恢复 SDK 上下文。
- `TrialCapture.collect()` 存储 HTTP 业务响应中的旧序列事件，标准字段继续进入 ExecutionRecord。SDK Span 带独立 ID 和来源，在另一个 HTTP 请求中到达 Collector。
- `TraceStore.refresh()` 汇总批次并校验父子关系、结束状态和收到数量。外部 Trial 最多等待约 650 ms 接收已配置 SDK 的证据，然后 `snapshot(..., seal=True)` 固定视图。
- `bind_snapshot()` 把 SDK Span 投影到 `trace_spans`，把 HTTP 事件映射到 `trace_event_refs`。操作者导入的档案证据可关联已有 Trial 供查看，评分投影选用 SDK 和 HTTP 来源。迟到证据保留于实时 Trace，需要时可创建同 Trial 的新快照并显式重评分。
- `explainability.project_check()` 利用字段路径及快照引用帮助下钻历史结果。旧报告缺快照时基于已存证据降级解释。

### 在线观测、评分与反馈

- `online_metrics.read_traces()` 在一致读视图中筛选有可信来源、标记为在线且与 Run/Trial 无关的 Trace。单次查询设时间、条数和投影体积上限。显式声明已核实的导入 Outcome 保存于 Trace 元数据，供业务任务完成率计算。
- `OnlineCenter.schedule_loop()` 每轮扫描抽样、已结束告警窗口及巡检计划，轮间等待约 5 秒。分组样本仍在 `collecting` 时跳过。抽样按策略修订、请求配额和队列容量判断，`enqueue()` 在事务里固定快照和任务。上限及数据完整性保护队列规模。
- `work_one()` 用独立线程从在线仓储领取 `pending`，执行确定性 Grader，写 `evaluations.result`。未知结果可建立人工复核待办，持久化评分、复核和告警。手工重评分生成关联原任务的新评分。
- `OnlineOperations.dispatch_patrol()` 将主动巡检提交给离线 `Backend.start()`，标记巡检来源并保存关联 Run。采集质量和执行状态、评分质量、已核实业务 Outcome 分别聚合。
- `AttributionCenter` 从冻结结果绑定失败证据，`CaseCenter.review()` 核实候选，`EvaluatorCenter.calibrate()` 固定参考标签和评分版本。`iteration_center.assess()` 对比标准或执行证据，再由独立审核接口保存结论。

```mermaid
flowchart LR
    HTTP["HTTP 响应 · TrialCapture.collect"] --> Traces["TraceStore"]
    SDK["SDK v1 · trace_api.route / ingest"] --> Traces
    Traces --> Trial["TraceStore.snapshot · 离线 Trial"]
    Trial --> Report["ExecutionRecord → build_report"]
    Traces --> Online["read_traces / OnlineCenter.sample"]
    Online --> Frozen["evidence_snapshots → OnlineCenter.work_one"]
    Frozen --> Reviews["在线评分 → 人工复核与校准"]
    Frozen --> Attr["在线归因 / Case 候选"]
    Report --> Attr
    Reviews --> Iteration["迭代候选试评 / compare / review"]
    Attr --> Iteration
```

[Trace 采集验收](trace-center-verification.md) · [在线监控验收](online-evaluation-monitoring-verification.md) · [Explainability 验收](explainability-verification.md)

## 持久化边界

| 数据范围 | 实现 | 一致性边界 |
| --- | --- | --- |
| Trace、Span、投递、Trial 映射和 Trace 快照 | 本地 `traces.sqlite3` 或 PostgreSQL 的 `trials`、`traces`、`spans`、`evidence`、`trace_delivery`、`trace_imports`、`snapshots`。 | 单批次事务内归并、去重、更新完整性，按 `agent_id` 与 `trace_id` 关联。 |
| 在线抽评、告警与巡检 | 本地 `online.sqlite3` 或 PostgreSQL 的 `configurations`、`evaluations`、`evidence_snapshots`、`sampling_scans`、`reviews`、`alerts`、`observations`、`patrol_executions`、`receipts`。 | 同事务保存队列回执与相关状态，策略配置按修订冻结。在线证据默认保留 90 天，可用 `PROJECT_B_ONLINE_RETENTION_DAYS` 调整到 7–365 天；候选、复核等引用影响快照清理。 |
| Agent、Case 与 Suite | 工作台卷中的 `agents.json`、`cases/`、`suite-catalog/`、`case-candidates/`，并识别兼容的 `suites/`。 | Backend 和 Catalog 以版本、目录写锁、原子替换及 Catalog 写入日志保护本机更新。 |
| Evaluator、归因与迭代 | `evaluator-center.json`、`attributions/`、`iterations.json`，旧规则位于 `rules/`。 | 通过 Backend 锁与原子文件保存版本、人工操作和回执。 |
| 离线 Run 与 Job | `runs/{run_id}/` 中的快照、Job、证据记录和报告。 | Run 目录原子接单，逐轮文件更新和恢复状态依赖本机文件系统。 |

PostgreSQL 仓储通过 SQLAlchemy 连接池和 psycopg 驱动运行。`PostgresTraceStore` 与 `PostgresOnlineStore` 复用原仓储抽象。读取使用 `REPEATABLE READ`，写入分别持有事务级 advisory lock。`0001_centers` 管理中心表、索引及 JSONB 数据，仓储依赖这一迁移版本。在本地模式 SQLite 使用 WAL。 [仓储代码](../project_b/database.py) · [迁移代码](../migrations/versions/0001_centers.py) · [领域数据](data-model.md)

## 部署与验证

Compose 以 `postgres → migrate → api` 启动。`postgres-data` 用于数据库，`workbench-data` 挂载到 `/var/lib/project-b`。两者共同保存完整业务数据，部署迁移和备份应同时考虑。独立 FAQ Agent 或其他外部 Agent 由操作者运行。持久化数据库迁移脚本 `project_b.migrate_centers` 处理两个中心的历史 SQLite 文件，先备份/校验，再按源记录导入，离线本地目录仍由工作台直接使用。

```mermaid
flowchart LR
    PG["postgres · pg_isready"] -->|健康| Migrator["migrate · alembic upgrade head"]
    Migrator -->|成功退出| API["api · /health/ready"]
    PG --> SQL[("postgres-data")]
    API --> PG
    API --> Files[("workbench-data")]
    Browser["本机浏览器"] -->|同源 127.0.0.1:8765| API
```

阶段二历史验收交叉验证真实 FAQ 样本、PostgreSQL 与强制中断后的回执、证据及报告。本次文档验收用隔离实例复跑两组 Chrome 流程和重启读回，另启动独立 Compose 项目，验证 Alembic 完成、PostgreSQL 就绪、API 重启前后健康及核心读接口。生产规模吞吐和多实例故障切换尚无验证结论。 [启动指南](../README.md#16-快速启动与使用指南) · [阶段二集成验收](stage2-integration-acceptance.md) · [基础设施验收](infrastructure-verification.md)
