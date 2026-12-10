# 项目 B 后端架构

项目 B 由 Uvicorn 运行 FastAPI 工作台，沿用现有运行器、评测器和报告逻辑。运行器接受 Fixture、已有记录或外部 Agent HTTP 运行计划，固定测试集、用例和评分配置。工作台同时支持本地文件存储和 PostgreSQL 中心存储。离线 Run 已采用本地持久化 Job 队列与轻量执行/评分 Worker。

## 模块职责

| 模块 | 职责 |
| --- | --- |
| project_b/catalog.py、project_b/data.py | 测试集及 Case 版本、输入和评分标准验证、冻结 |
| project_b/agent_registry.py | Agent 注册、不可变配置版本与环境变量凭据引用 |
| project_b/mapping.py、project_b/agent_http.py | 公开输入映射、目标校验、认证、连接及响应边界 |
| project_b/agent_adapters.py | 统一 prepare、submit、wait、collect，支持同步调用与异步任务查询 |
| project_b/runner.py | 逐 Case、逐 repeat、逐轮执行，维持会话并构建记录 |
| project_b/records.py | Fixture 展开、规范化记录、多轮序列、观测与指标校验 |
| project_b/jobs.py、project_b/service.py、project_b/run_progress.py | 持久化 Run Job 队列、独立执行/评分 Worker、Trial 阶段、SSE、失败隔离及历史重评分 |
| project_b/assertions.py、project_b/checks.py | 嵌套 JSON 路径、声明式规则、四态及七维判定 |
| project_b/judge.py | 独立语义评分、校验来源与引用、单独记录资源开销 |
| project_b/reports.py | Case 和 Suite 统计、重复观测、JSON/HTML 报告 |
| project_b/regression.py | 历史比较、可比条件、评分差异及兼容候选验证 |
| project_b/store.py | 原子落盘、目录写锁及中断标记 |
| project_b/web.py、project_b/api.py | FastAPI 请求边界、版本化路由、SSE、统一错误和同源资源 |
| project_b/settings.py、project_b/database.py | 配置与凭据引用、SQLAlchemy 连接池及中心仓储 |
| examples/seven_dimensions/server.py、web/project-b/ | Uvicorn 启动命令和原生工作台 |

## 评测工作流

```mermaid
flowchart LR
    UI[工作台] --> API[版本化 API]
    API --> Catalog[Suite 与 Case 版本]
    API --> Registry[Agent Registry]
    API --> Queue[持久化 Run Job 队列]
    Queue --> Runner[执行 Worker]
    Registry --> Runner
    Catalog --> Runner
    Fixture[Fixture 数据] --> Record[统一 ExecutionRecord]
    Import[导入执行记录] --> Record
    Runner --> Adapter[同步或异步 HTTP Adapter]
    Adapter --> External[外部 Agent]
    External --> Record
    Runner --> Record
    Record --> Evaluation[评分 Worker]
    Evaluation --> Rules[确定性断言]
    Evaluation --> Judge[可选 LLM Judge]
    Rules --> Result[四态与七维汇总]
    Judge --> Result
    Result --> Report[持久化 JSON 与 HTML 报告]
    Report --> Compare[历史比较]
    Record --> Rescore[历史记录重评分]
    Rescore --> Runner
```

## 版本及调度

- Suite 版本保存 Case 快照。Case 纳入 Suite 快照后冻结该 Case 版本。Suite 版本被一次运行引用后冻结该 Suite 版本，包括被排队或中断的运行。
- Fixture 和导入模式接单时验证执行数据。HTTP 模式接单时固定 Agent 配置版本，验证执行次数与会话模式，生成逐题执行计划。三种模式通过同一个目录重命名发布初始状态、Job 描述和 Suite 快照。调度线程按提交时间领取 Job，执行与评分使用独立有界 Worker。每次执行先落盘用例结果，再更新进度。
- Adapter 同步模式在 POST 返回后收集结果。异步模式在 POST 返回任务 ID 后立即持久化，再轮询状态，终态成功时收集结果。GET 网络故障可以有限重试。Case 提交 POST 只发一次，多轮中某轮失败结束该次执行，后续 Case 照常处理。
- Case 执行失败和单题评测异常都随结果保存。平台发生致命错误时 Run 标为 failed。服务重启后，新队列中从未领取的 Job 继续排队；已经领取但未完成的 Run（包括旧版排队记录）标为 failed / INTERRUPTED，保留已落盘的 Case、执行记录、外部任务 ID 和幂等回执，不自动重复有副作用的调用。
- 重评分读取当时的 Suite 快照和已保存记录，可局部覆盖 expected、checks 或 rubric。新运行保存自己的评分配置、scoring_revision 和来源运行关系。
- 历史比较分别提供执行来源、评分条件及差异。评分器或规则发生变化时仍展示交集变化，并标记为不可直接比较。通过旧入口显式使用 rule_version_id 的运行仍可使用候选规则验证。

## 持久化与运行环境

- agents.json 保存 Agent 版本与写请求回执。对外返回的历史快照仅保留鉴权类型及请求头名称。
- suites/ 兼容上一版测试集文件。suite-catalog/ 保存各测试集的版本集合及删除后的空集合。cases/ 保存独立 Case 版本。
- runs/<run_id>/ 包含 request.json、suite.json、source-records.json、records.json、status.json、cases/、report.json 和 report.html；新任务额外包含 job.json（含冻结的外部执行计划，无凭据）。HTTP 运行额外在 executions/ 逐条保存规范化记录，异步任务 ID 存在 external-tasks.json。
- 报告从磁盘读取，支持历史格式。评测资料写入用户指定本地目录，密码和令牌从本地环境配置读取，裁判快照只保存模型、评分器版本、估算费率和配置指纹。
- 进程持有独占目录写锁。写入使用同目录临时文件和原子替换。ACL、文件系统权限与备份由本机提供。

运行进度与 SSE 事件一起原子写入 Run 状态。事件序列覆盖 Run 开始、Trial 执行、评测与终态。应用重启时保留未领取的 Job（已领取但未完成的本地运行标记为中断），历史事件仍可通过游标补发。 [基础设施验收记录](infrastructure-verification.md)

[API 契约](api-contract.md) · [核心数据结构](data-model.md)


## Trace 采集、存储与查看

`trace_protocol.py` 复用 SDK v1 的运行时校验，负责按 Agent 鉴权、限流、严格 JSON 读取及上传前脱敏。Trace 仓储在 SQLite 或 PostgreSQL 事务中维护关联、Span、批次与快照。`trace_api.py` 提供组合筛选、详情、导入导出，Trace 页可通过 URL 恢复证据版本与选中节点。

Runner 先保存 Trial 和本轮 Trace ID，再通过 v1 请求头调用 Agent。同步及异步 Adapter 沿用原业务响应映射。异步 Agent 应在提交阶段捕获请求头，并在执行任务中绑定 SDK 上下文。SDK Collector 可在执行期间独立持久化 Span。已配置 SDK 凭据的 Trial 在业务执行后最多额外等待约 650 ms；随后原子固定快照并把评测用记录交给 Evaluator。迟到事件仍归到原 Trace，最新页会反映变化，历史报告按照快照读取。

旧事件和 SDK Span 各自保留标识与来源。Adapter 的 HTTP 业务输出及明确映射的指标继续作为执行记录。Evaluator 对旧规则优先使用已映射的对应类型事件，新断言可直接引用 `trace_spans`。文件可以由操作者关联到同 Agent 的已有 Trial，导入证据在历史和新评测快照中均不参与评分。

当前运行方式为同源回环工作台。Collector 另外校验每个 Agent 的专用凭据。数据目录使用进程级写入锁。本地 SQLite 使用 WAL。PostgreSQL 连接池在事务完成后归还连接，中心写事务通过事务级锁保持原有批处理一致性。 [Trace 规格](trace-center-spec.md)

## 在线评测与监控

Collector 通过 Trace 仓储保存已验证的 SDK 证据及投递计数。在线中心按信封流量标记和 Run/Trial 关联筛选，在一致读视图计算运行指标。存储范围一次最多 31 天、20,000 个 Trace、48 MiB 内存投影。请求规模超限时提示缩小范围。模型统计使用实际观测的 Span。Agent 汇总使用明确上报的总量或去重后的模型消耗。

在线中心通过独立的在线调度线程及一个评测执行线程保存状态。调度每 5 秒扫描启用策略、已结束规则窗口及巡检计划。线程与离线 Job Worker 分开。确定性评测有超时、单次重试和重启恢复。巡检是在线中心调度的独立 Run，由执行中心提交到相同的持久化 Job 队列。告警、候选与复核操作持久化并保留证据引用。

平台把在线样本复制为已脱敏证据快照。评测结果与策略版本及发布检查版本一同冻结。Case 中心处理候选审核及数据集发布。复核联动保存待处理记录。保留期限由 PROJECT_B_ONLINE_RETENTION_DAYS 配置，默认 90 天，范围 7–365 天，仍被候选或复核引用的快照继续保留。

[在线评测与监控规格](online-evaluation-monitoring-spec.md) · [验收](online-evaluation-monitoring-verification.md)

## 当前 Compose 部署

```mermaid
flowchart LR
    B[本机浏览器] --> A[FastAPI 与 Uvicorn]
    A --> V[工作台持久化卷]
    A --> P[(PostgreSQL)]
    M[Alembic 迁移容器] --> P
    M -->|迁移完成后启动| A
    P --> D[数据库持久化卷]
```

后续 Run 与 Trial 调度、独立 Worker、故障恢复和对象存储图见基础设施规格中的目标架构。 [基础设施规格](infrastructure-spec.md#目标架构图)

基础 Job 队列的边界、调度及恢复语义：[轻量 Job 队列说明](job-queue.md)。
