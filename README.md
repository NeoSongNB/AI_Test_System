# 自进化 Agent 评测平台 · AI_Test_System

项目 B 把外部 Agent 的执行、证据、评分和迭代记录串在一个工作台里。维护者可以用同一套测试集比较两个 Agent 版本，也可以保留原始执行证据，单独检验评分标准的修改。

本文对应阶段二集成验收基线 `63d6396`。想先上手，可以直接看[快速启动](#16-快速启动与使用指南)。业务验收、运行证据和部署细节分别见[阶段二集成验收](docs/stage2-integration-acceptance.md)与[后端架构](docs/backend-architecture.md)。

## 目录

1. [项目介绍](#1-项目介绍)
2. [功能架构](#2-功能架构)
3. [系统技术架构](#3-系统技术架构)
4. [核心概念与数据模型](#4-核心概念与数据模型)
5. [Agent 接入中心](#5-agent-接入中心)
6. [Case 中心](#6-case-中心)
7. [Trace 中心](#7-trace-中心)
8. [Evaluator 中心](#8-evaluator-中心)
9. [评测执行中心](#9-评测执行中心)
10. [报告与归因中心](#10-报告与归因中心)
11. [在线评测与监控中心](#11-在线评测与监控中心)
12. [迭代中心](#12-迭代中心)
13. [基础设施与工程化设计](#13-基础设施与工程化设计)
14. [端到端案例演示](#14-端到端案例演示)
15. [项目目录结构](#15-项目目录结构)
16. [快速启动与使用指南](#16-快速启动与使用指南)
17. [项目成果与当前边界](#17-项目成果与当前边界)
18. [技术设计亮点](#18-技术设计亮点)

## 1. 项目介绍

Agent 会在运行中选择模型、Skill 和工具，接受多轮输入，并受到外部接口、权限和环境状态的影响。最终答复相似的两次运行，可能走了不同的调用路径。一份只比较最终文本的静态题库很难发现重复调用、计划偏离、越权或耗时退化。单次运行也不足以观察同一道题的稳定性。

工作台面向 **Agent 开发者、业务评测与质量人员、模型应用运维人员**。开发者用外部 HTTP 接口跑回归，评测员用明确的 Rubric 和人工判定校准标准，运维人员从持续上报的 Trace 中定位延迟、异常与评测失败。与只交付分数和排名的流程相比，项目 B 还保存可下钻的证据、把失败审核为可复用 Case，并保留候选方案的对照实验和审核依据。

「自进化」体现为两个由人推动的循环。Agent 循环用相同标准检验行为变化，Evaluator 循环用相同证据检验评分变化。平台负责记录、评分、比较和校验发布条件，维护者负责修改外部 Agent，评测员负责确认判断和标准。

```mermaid
flowchart LR
    Connect["AgentRegistry · 注册配置"] --> Run["Backend.start · 离线评测"]
    Connect --> Trace["POST /api/v1/traces · 在线观测"]
    Run --> Failure["报告或在线抽评发现问题"]
    Trace --> Monitor["OnlineCenter · 监控与抽评"] --> Failure
    Failure --> Attr["AttributionCenter · 审核归因"]
    Attr --> Case["CaseCenter · 候选回流"]
    Attr --> Change["IterationCenter · 登记候选变更"]
    Case --> Regression["固定版本回归或同证据重评分"]
    Change --> Regression --> Review["人工审核"]
    Review -->|后续版本| Connect
```

## 2. 功能架构

```mermaid
flowchart TB
    UI["Agent 评测工作台"] --> Onboard["Agent 接入中心 · AgentRegistry"]
    UI --> Cases["Case 中心 · CaseCenter"]
    UI --> Traces["Trace 中心 · TraceStore"]
    UI --> Scoring["Evaluator 中心 · EvaluatorCenter"]
    UI --> Runs["评测执行中心 · Backend / RunQueue"]
    UI --> Reports["报告与归因中心 · build_report / AttributionCenter"]
    UI --> Online["在线评测与监控中心 · OnlineCenter"]
    UI --> Iteration["迭代中心 · IterationCenter"]
    Infra["基础设施 · FastAPI / 本地卷 / PostgreSQL"] --- UI
```

| 模块 | 为什么需要 | 子功能 | 接收输入 | 产出 | 依赖 → 下游 |
| --- | --- | --- | --- | --- | --- |
| Agent 接入中心 | 隔离外部应用协议差异 | 注册、配置版本、同步/异步适配、SDK 接入 | 实际端点、映射、凭据引用、SDK 批次 | Agent 配置快照、HTTP 执行结果、SDK Trace | 外部 Agent 与基础设施 → 执行、Trace、监控 |
| Case 中心 | 把样本和标准固定为可重复使用的资产 | 创建、导入、AI 辅助、候选审核、评测集发布 | 输入、运行条件、检查、失败证据 | Case 版本、发布的 Suite 快照 | Catalog、归因与在线样本 → 执行、Evaluator、在线策略 |
| Trace 中心 | 保留结论背后的调用证据 | Collector、导入导出、调用树、快照 | SDK 批次和 HTTP 轨迹 | Span、完整性状态、快照引用 | 接入与仓储 → 执行、报告、在线 |
| Evaluator 中心 | 单独管理和校准评分标准 | Rubric、草稿发布、重评分、人工复核、校准 | Case、评测证据、人工判定 | 评分定义、四态结论、一致性结果 | Case、执行和在线复核 → Run、抽评、迭代 |
| 评测执行中心 | 可靠地调度并复现评测 | 批量与重复执行、队列、两类 Worker、SSE | 模式、版本、执行输入或已存记录 | Run、Trial、ExecutionRecord、报告 | 接入、Case、Trace、Evaluator → 报告、巡检、迭代 |
| 报告与归因中心 | 让失败能定位并转为行动 | 汇总、证据下钻、比较、人工归因、回流 | 运行结果、在线评分、证据快照 | 指标、归因、候选 Case 来源 | 评测、Trace、在线 → Case、迭代 |
| 在线评测与监控中心 | 从实际业务调用中发现问题 | 在线观测、抽评、阈值、巡检、复核 | 在线 Trace、Outcome、已发布标准、策略 | 看板、评分、告警、巡检 Run、复核待办 | Trace、Case、Evaluator、执行 → 报告、Case、Evaluator |
| 迭代中心 | 用可比的证据审核变更 | Agent 候选回归、Rubric 试评、校准对比、审核发布 | 基线、候选、归因、校准结果 | 比较门禁、审核记录、显式发布的 Evaluator | 归因、执行、Evaluator → 维护者、后续 Run 与抽评 |
| 基础设施 | 给跨模块流程提供一致的运行环境 | API、配置、锁、仓储、健康检查、部署 | HTTP 请求、本地配置、持久化数据 | 业务响应、进度流、可读回的记录 | Uvicorn、文件系统及可选 PostgreSQL → 各业务中心 |

```mermaid
flowchart LR
    Agent["Agent 配置版本"] --> Backend["Backend.begin"]
    Suite["CaseCenter.publish · Suite 快照"] --> Backend
    Eval["EvaluatorCenter · 发布版本"] --> Backend
    Eval --> Policy["OnlineCenter.configure"]
    Suite --> Policy
    Backend --> Exec["execute_case · ExecutionRecord"]
    SDK["Agent SDK · 批量上报"] --> Store["TraceStore · Trace / Span"]
    Exec -->|HTTP 响应证据| Store
    Store -->|Trial 快照| Score["Backend.score_case"]
    Exec --> Score --> Report["build_report"]
    Store -->|独立在线 Trace| Online["OnlineCenter.sample / work_one"]
    Policy --> Online
    Report --> Attr["AttributionCenter"]
    Online --> Attr
    Attr --> Candidate["CaseCenter.add_candidate / review"]
    Attr --> Loop["IterationCenter · 比较与审核"]
    Candidate --> Suite
    Loop -->|修订标准显式发布| Eval
```

## 3. 系统技术架构

```mermaid
flowchart TB
    UI["表现层 · index.html / app.js / 各中心 JS"] --> Web["API 层 · Uvicorn → FastAPI create_app"]
    Web --> Route["API 分发 · api.dispatch / run_events"]
    Route --> Domain["核心业务 · Backend / CaseCenter / EvaluatorCenter / OnlineCenter / AttributionCenter / IterationCenter"]
    Domain --> Jobs["调度与执行 · RunQueue / StageWorkers / OnlineCenter 后台循环"]
    Jobs --> External["接入与证据 · execute_case / HTTP Adapter / TrialCapture"]
    External --> Agent["独立 Agent 进程"]
    Agent -->|SDK v1 上报| Web
    Route --> Collect["trace_api.route / TraceStore.ingest"]
    Collect --> DB["持久化 · PostgreSQL 或本地 SQLite（Trace / Online）"]
    Domain --> Files["持久化 · Catalog、Run、Job、归因等本地文件"]
    Jobs --> Files
    Domain --> DB
```

| 层 | 实现与职责 |
| --- | --- |
| 前端表现层 | 原生 HTML、CSS、JavaScript，与 API 同源。`app.js` 管导航、评测表单、报告和进度，各中心脚本负责各自页面。 |
| API 接入层 | Uvicorn 提供 ASGI HTTP 服务。FastAPI 挂载静态工作台、健康检查、Collector 和 SSE，管理应用生命周期。`versioned_api()` 把同步领域逻辑放到线程池执行。 |
| 核心业务层 | `api.dispatch()` 路由至各领域模块。模块通过 Python 调用复用 Catalog、Backend、仓储及快照对象。 |
| 任务调度与执行层 | 离线两个调度线程领 Run，Execution Worker 执行 Agent，Evaluation Worker 执行评分。在线抽评和巡检还有自己的后台循环。 |
| Agent 接入与证据采集层 | HTTP Adapter 做协议转换，`TrialCapture` 关联 HTTP 响应和 SDK Trace，Collector 校验、脱敏和归并。 |
| 数据持久化层 | PostgreSQL 或 SQLite 存 Trace/Online 中心数据。离线领域继续用工作台目录的版本文件、运行目录和 JSON/HTML 报告。 |

```mermaid
flowchart LR
    Browser["本机浏览器 · 127.0.0.1:8765"] --> API["api · Uvicorn / FastAPI"]
    Agent["独立 Agent · 由操作者部署"] -->|SDK Collector| API
    API -->|HTTP 执行| Agent
    PG["postgres · PostgreSQL 16"] -->|pg_isready| Migrator["migrate · alembic upgrade head"]
    Migrator -->|迁移完成| API
    API -->|SQLAlchemy + psycopg| PG
    PG --> PgVol[("postgres-data")]
    API --> LocalVol[("workbench-data · /var/lib/project-b")]
```

| 仓储 | 当前范围 |
| --- | --- |
| PostgreSQL（设置 `PROJECT_B_DATABASE_URL` 后） | Trace、Span、交付记录、Trial 关联及 Trace 快照，在线策略与修订、在线任务、证据快照、复核待办、告警、巡检及回执。Alembic `0001_centers` 建表和索引，SQLAlchemy 与 psycopg 管理连接和事务。 |
| 本地 SQLite（未配置 PostgreSQL） | 同一 Trace/Online 仓储接口的本地实现。业务实体仍由下列文件保存。 |
| 本地目录（两种部署均使用） | Agent 配置、Case、评测集、候选、旧规则、Evaluator 定义和人工标签/校准、离线 Job/Run、执行记录、报告、归因与迭代。 |

模块化单体适合当前本地小规模验证。跨模块流程直接共享发布定义和冻结证据，部署只维护一个 API 实例，执行与评分通过线程池获得调度隔离。把这些模块拆成网络服务会额外引入跨服务协议、鉴权和状态同步成本。SSE 由 `web.run_events()` 转发 Run 目录里的事件，通过 `Last-Event-ID` 或 `after` 恢复游标，连接异常时前端可回退到状态查询。Compose 将数据库、一次性迁移和 API 按依赖顺序启动。统一离线数据库迁移仍属后续范围。 [后端架构](docs/backend-architecture.md) · [迁移代码](migrations/versions/0001_centers.py) · [部署清单](compose.yaml)

## 4. 核心概念与数据模型

以下为领域关系。图中的联系由业务 ID、版本和快照引用实现，跨本地文件与数据库的关系由应用校验。

| 概念 | 代码里的实际表示与职责 |
| --- | --- |
| Agent | `AgentRegistry` 以 `agent_id` 标识逻辑 Agent，提供注册与配置历史。 |
| AgentVersion | `config_version` 是平台注册配置版本，冻结进 Run 的 Agent 快照。SDK `agent_version` 由生产者上报，接入时需与执行配置对齐。外部发布仍需维护者实际部署。 |
| Case | `case_id` 与 `case_version` 固定输入、多轮步骤、预期和检查。 |
| Dataset / Suite | 代码称 `Suite` 或评测集，以 `suite_id` 标识，包含内嵌 Case 或来自 Case 库的定义。 |
| DatasetVersion | 用 `(suite_id, suite_version)` 定位。Case 中心发布时冻结成员及 `scoring_snapshot`。 |
| Metric | 评分维度或统计口径，例如 `result`、延迟、Token 和 Pass@k。由维度键及指标字段表达。 |
| Rubric | 独立 Evaluator 版本中的 `rubrics` 条目，含分类、可选 Case 范围及可执行 `check`。旧 Suite 也可直接带 `checks` 或兼容规则引用。 |
| Grader | `assertions.py` / `checks.py` 中的确定性检查逻辑及 `judge.py` 的 `Judge`，按类型运行。 |
| Evaluator | `EvaluatorCenter` 管理评分标准、复核及校准。选择评分器时直接绑定版本，版本间用 `parent_version_id` 派生。 |
| EvaluatorVersion | `version_id`、`status`、发布后的 `snapshot_hash`。`evaluator_version` 也用于标识底层评分引擎版本，二者各有用途。 |
| Run | `run_id` 对应离线运行目录、输入快照、进度、已归一记录与报告。 |
| Task | 调度单元是 Run 级 `job.json`。异步 Agent `task_id` 是外部任务句柄，在线 `online_execution_id` 是独立在线业务样本。 |
| Trial | Run 对一个 Case 的某次执行，按 `case_id + repeat_index` 标识轮次。外部执行另用稳定 `trial_id` 关联 Trace，异步多轮可有多个外部任务。 |
| ExecutionRecord | `records.normalize_record()` 归一的单次执行证据，含输入输出、运行状态、指标、轨迹、环境与可选快照引用。 |
| Trace | `(agent_id, trace_id)` 标识一条关联调用轨迹，含来源、完整性、Run/Trial 引用和 Span。 |
| Span | `span_id` 标识调用，`parent_span_id` 指向父调用，记录类型、时段、状态及获准采集的属性。 |
| Outcome | 在线 Trace 导入元数据中的核实业务结果。导入路径通过 `outcome_verified` 明确证据是否核实。离线 `result` 维度表达配置检查的结果。 |
| EvaluationResult | 离线 Trial 文件保存 `checks`、`dimensions`、`case_status` 及解释引用。在线 `evaluations.result` 保存质量及 `rubric_results`。 |
| AttributionRecord | `AttributionCenter` 写入的归因，绑定离线轮次或在线 Evaluation、失败 Check、证据、人工分类及候选 ID。 |
| IterationRecord | `IterationCenter` 写入的 Agent 或 Evaluator 方案、版本、比较、校准引用及审核历史。 |

```mermaid
erDiagram
    AGENT ||--|{ AGENT_CONFIG_VERSION : versions
    CASE ||--|{ CASE_VERSION : versions
    SUITE ||--|{ SUITE_VERSION : versions
    SUITE_VERSION }o--|{ CASE_VERSION : freezes
    EVALUATOR_VERSION ||--|{ RUBRIC : defines
    SUITE_VERSION ||--o{ RUN : selects
    EVALUATOR_VERSION o|--o{ RUN : grades
    AGENT_CONFIG_VERSION o|--o{ RUN : executes
    RUN ||--|| RUN_JOB : schedules
    RUN ||--|{ TRIAL : plans
    CASE_VERSION ||--o{ TRIAL : exercises
    TRIAL ||--o| EXECUTION_RECORD : captures
    TRIAL ||--o| EVALUATION_RESULT : scores
    TRIAL o|--o{ TRACE : correlates
    TRACE ||--o{ SPAN : contains
    ONLINE_EXECUTION ||--o{ ONLINE_EVALUATION : samples
    ONLINE_EXECUTION ||--o| OUTCOME : verifies
    ONLINE_EXECUTION o|--o{ TRACE : groups
    EVALUATION_RESULT o|--o{ ATTRIBUTION : evidence
    ONLINE_EVALUATION o|--o{ ATTRIBUTION : evidence
    ATTRIBUTION o|--o{ ITERATION : informs
```

```mermaid
flowchart TD
    Run["Run · 用户提交一次评测"] --> Job["Run Job · job.json / status.json"]
    Job --> Trial["Trial · Case + repeat_index"]
    Trial --> Turns["一个或多个 turn"]
    Turns --> Tasks["async_http 时可保存外部 task_id"]
    Trial --> Record["ExecutionRecord → 单轮评分"]
```

```mermaid
flowchart LR
    Trace["Trace · trace_id"] --> Agent["Agent Span · root"]
    Agent --> Skill["Skill Span · parent_span_id 指向 Agent"]
    Skill --> Tool["Tool Span · parent_span_id 指向 Skill"]
    Skill --> LLM["LLM Span · parent_span_id 指向 Skill"]
```

```mermaid
flowchart LR
    Config["agent_id + config_version"] --> Snapshot["Backend.begin · Run 快照"]
    Case["case_id + case_version"] --> Suite["suite_id + suite_version · scoring_snapshot"]
    Suite --> Snapshot
    Eval["version_id + snapshot_hash"] -->|Evaluator 定义与分类| Snapshot
    Snapshot -->|执行和评分输入| Run["Run · suite.json / status.json"]
    Run -->|按 Trial| Frozen["ExecutionRecord + trace_snapshot_id"]
    Frozen --> Rescore["Backend.rescore · 原证据 + 候选标准"]
```

独立版本使维护者可以更换执行端、题库或标准中的一个变量。接单时把实际定义和版本绑定到 Run，避免排队期间编辑改变评分。证据也在使用时冻结，历史报告仍能打开原 Span，晚到事件可以补充实时 Trace，原快照继续可查。外部端点、模型和工具状态仍会变化，重复实验还需固定实际部署及 `environment_id`。 [核心数据结构](docs/data-model.md) · [快照落盘](project_b/service.py)

## 5. Agent 接入中心

HTTP 通道回答「怎么发起和取回一次执行」，SDK 通道回答「执行内部发生了什么」。HTTP 可单独使用。需要模型、工具和 Skill 的细粒度证据时，再在 Agent 进程中启用 SDK，两路数据在 Trial 汇合。

```mermaid
flowchart LR
    Registry["POST /api/v1/agents → AgentRegistry"] --> Runner["runner.execute_case"]
    Runner --> Sync["SyncHttpAdapter"]
    Runner --> Async["AsyncHttpAdapter"]
    Sync --> Agent["外部 Agent"]
    Async --> Agent
    Agent -->|业务响应 / 可选旧 trace 事件| Capture["TrialCapture.collect"]
    Agent --> SDK["Client.trace / ContextVar"]
    SDK -->|SDK v1 批次| Collector["POST /api/v1/traces"]
    Collector --> Store["TraceStore.ingest"]
    Capture --> Store
    Store --> Frozen["TrialCapture.freeze · ExecutionRecord 引用快照"]
```

### HTTP 注册、映射与会话

- `POST /api/v1/agents` 注册 Agent 和首个配置，`POST /api/v1/agents/{id}/versions` 保存新配置。`AgentRegistry` 校验 `base_url`、适配器类型、路径、会话模式、超时和鉴权配置。凭据通过 `secret_ref` 读取环境变量。
- `mapping.request_body()` 将 `case.input`、`case.context`、`case.environment` 的公开部分、`turn.input` 及允许的会话信息映射到 HTTP 请求。评分预期、Rubric 与私有环境字段留在评测侧。`BaseAgentAdapter.collect()` 按响应路径抽取输出、可选业务状态、轨迹、指标与产物。
- `execute_case()` 为每个 Trial 创建独立会话 ID。`session_id` 模式将同一 ID 传给同一 Trial 的多个轮次，`history` 模式携带本 Trial 对话历史，`stateless` 仅接受单轮用例。
- 请求超时和 Trial 执行 deadline 同时生效，后者覆盖提交、轮询和多轮流程。异步可在约束内重试读取，初始 POST 只提交一次。HTTP、映射、外部失败或需要人工交互可成为该 Trial 的执行错误，报告保留已观察结果与原因。 [HTTP 契约和完整示例](docs/agent-integration-guide.md)

```mermaid
sequenceDiagram
    participant W as Execution Worker
    participant A as SyncHttpAdapter
    participant S as 外部 Agent
    participant C as TrialCapture
    W->>C: headers(turn) 预留 Trace ID
    W->>A: prepare(context)
    W->>A: submit(request)
    A->>S: POST 配置路径
    S-->>A: HTTP 响应
    W->>A: wait() / collect()
    A-->>W: ExecutionResult
    W->>C: collect() 保存响应证据
    W->>C: freeze() 绑定 Trial 快照
```

```mermaid
sequenceDiagram
    participant W as Execution Worker
    participant A as AsyncHttpAdapter
    participant S as 外部 Agent
    participant D as Run 目录
    W->>A: prepare() / submit()
    A->>S: POST 配置路径
    S-->>A: task_id
    A->>D: submitted() 写 external-tasks.json
    W->>A: wait(task_id)
    loop 终态或执行 deadline
        A->>S: GET status_path
        S-->>A: 状态
    end
    opt 完成并配置 result_path
        A->>S: GET result_path
        S-->>A: 最终结果
    end
    A-->>W: 返回响应或执行错误
    W->>A: 有响应时 collect()
```

### SDK 采集与参考 Agent

在 Agent 的 Python 环境执行 `python -m pip install ./sdk/python`，或使用 SDK 文档中的固定提交安装命令。进程复用一个 `project_b_agent_sdk.Client`，配置 Collector 地址、Agent ID、版本和专用 Key。`@client.trace(name, node_type)` 支持同步及异步函数，使用 `ContextVar` 传播 Trace/Span 父子上下文。后台 exporter 通过有界队列、批次、超时和有限重试发送已完成 Span，关闭时可 `flush()` / `close()`。排队超限时，业务函数仍按自身逻辑运行。

```mermaid
sequenceDiagram
    participant P as TrialCapture 或业务调用方
    participant F as FAQ Agent trace_context_from_headers
    participant S as SDK Client / Exporter
    participant C as POST /api/v1/traces
    participant T as TraceStore
    P->>F: POST /api/answer
    F->>S: 关联请求头或创建 online Trace
    F->>S: answer_faq → grounded_faq → lookup_faq / answer_with_model
    S->>C: SDK v1 Span 批次与结束标记
    C->>T: trace_api.route → ingest
    T-->>C: 去重 / 更新完整性
    F-->>P: status、source_id、message、usage
```

`faq_agent.py` 的 `registration()` 生成同步 HTTP 配置。`instrument()` 埋点 `answer_faq`（Agent）、`grounded_faq`（Skill）、`lookup_faq`（Tool）、`answer_with_model`（LLM），模型通过 `ChatCompletionsModel` 调用指定端点。离线请求带 `X-Project-B-Run-Id`、`X-Project-B-Trial-Id` 与 `X-Project-B-Trace-Id`。独立业务请求省略这些头，由 FAQ 示例设置 `metadata.traffic_source=online` 及 `task_phase=final`。在线与离线因此能在查询和抽样时隔离。Agent 接入 Skill 帮编码助手先核实实际入口，再生成映射、埋点和验收步骤。 [FAQ 接入手册](examples/external_agents/README.md) · [SDK](sdk/python/README.md) · [上报协议](sdk/python/docs/protocol-v1.md) · [Agent 接入 Skill](skills/project-b-agent-integration/SKILL.md)

## 6. Case 中心

Case 是一道有输入、预期、运行条件和检查的题。Suite 是一组 Case 的评测范围。`evaluation_scope` 为 `end_to_end` 时可关注最终输出与业务状态，为 `process` 时可用 Trace 检查实际工具、检索或步骤。`case_type` 的 `good`、`bad`、`challenge` 分别适合组织黄金样本、错题和边界挑战。具体判断仍由各条断言决定。

手动编辑适合少量测试条件，Case/Suite JSON 导入适合复用现有数据。`POST /api/v1/case-center/cases/generate` 可用独立配置的模型从测试目标生成 **1–8** 道建议，编辑、重新生成单条及确认入库由操作者控制。真实样本候选来自已记录的 Run、在线抽评或告警、外部执行记录和用户反馈。候选带来源和证据，按输入及环境检查重复，审核可补充预期与断言。导入和生成路径产生的样本来源有明确标签。

以下是仓库中 `reference-faq@1` 的一条原始 Case。`case_version` 省略时归一为 `"1"`。 [源文件](examples/external_agents/faq-suite.json)

```json
{
  "case_id": "faq-library",
  "title": "查图书馆周三开放时间",
  "input": {"topic": "library", "message": "请问图书馆周三几点开放？"},
  "checks": [
    {"check_id": "source", "dimension": "result", "type": "equals", "required": true, "source": "output.source_id", "expected": "demo-library-1"},
    {"check_id": "reply-exists", "dimension": "result", "type": "exists", "required": true, "source": "output.message", "expected": true}
  ]
}
```

| 字段 | 含义 |
| --- | --- |
| `case_id`、`title` | 稳定标识和工作台可读的场景名称。 |
| `input.topic`、`input.message` | FAQ Agent 的检索主题与用户问题，由注册配置映射进入请求。 |
| `checks[].check_id`、`dimension` | 单项评分标识及所在维度。两项均计入 `result`。 |
| `type`、`source`、`expected` | 比较操作、ExecutionRecord 中的证据路径、期望值。示例逐一验证结构化出处和回复字段是否存在。 |
| `required` | 纳入必过检查。两项验证业务契约和取证，回复语义需要另设 Rubric。 |

```mermaid
stateDiagram-v2
    state "候选待审" as Pending
    state "候选已拒绝" as Rejected
    state "Case 版本入库" as Catalog
    state "Suite 草稿" as Draft
    state "Suite 已发布并冻结" as Published
    [*] --> Pending: CaseCenter.add_candidate
    [*] --> Catalog: 手工保存或 JSON 导入
    Pending --> Pending: review save 更新 revision
    Pending --> Catalog: review approve
    Pending --> Rejected: review reject
    Catalog --> Draft: 加入指定版本的成员
    Draft --> Published: CaseCenter.publish
    Published --> Draft: 派生新 Suite 版本
```

```mermaid
flowchart LR
    Fail["失败 Run / 在线抽评 / 告警"] --> Source["快照、评分结果、Trace 引用"]
    Source --> Pool["CaseCenter.add_candidate · 候选池"]
    Source --> Attr["AttributionCenter.candidate · 已确认归因"] --> Pool
    Pool --> Review{"CaseCenter.review · 核实证据与检查"}
    Review -->|拒绝| Archive["保留审核记录"]
    Review -->|批准| Catalog["Case 库版本"]
    Catalog --> Suite["加入 Suite 草稿"]
    Suite --> Publish["POST /api/v1/case-center/suites/{id}/versions/{version}/publish"]
    Publish --> Run["后续离线回归或在线策略选择"]
```

发布须至少包含一道启用、具备适用检查的 Case。`CaseCenter.publish()` 保存成员与 `scoring_snapshot`（Case 标准与旧规则版本）。候选通过后可以写入指定 **草稿**，发布版本继续保留原成员。Case 中心发起的 Run 只接受已发布 Suite，历史套题仍可走兼容运行入口。 [数据字段与断言](docs/data-model.md) · [Case 路由](project_b/api.py)

## 7. Trace 中心

Collector 是 `POST /api/v1/traces` 的正式接收入口。它按 Agent 存储 Trace，保存 SDK 的 Span 树和结束标记，也可记录 HTTP 响应 `observation.trace` 的旧式顺序事件。`TraceStore` 提供按 Agent、版本、Run、Trial、来源、完整性和时间筛选、分页、详情、原始脱敏证据及导入导出。

```mermaid
flowchart LR
    SDK["SDK Span + trace end"] --> API["trace_api.route · 鉴权、校验和脱敏"]
    HTTP["HTTP observation.trace"] --> Legacy["TrialCapture.collect → TraceStore.legacy"]
    API --> Ingest["TraceStore.ingest / apply_batch"]
    Ingest --> Refresh["TraceStore.refresh · 聚合、父子检查、计数"]
    Legacy --> Refresh
    Refresh --> Store["Trace / Span / evidence · PostgreSQL 或 SQLite"]
    Store --> UI["Trace 中心 · 树、时间线、原始证据与导出"]
```

```mermaid
flowchart TD
    Trace["FAQ Trace · trace_id"]
    Trace --> Root["answer_faq · agent"]
    Root --> Skill["grounded_faq · skill"]
    Skill --> Lookup["lookup_faq · tool"]
    Skill --> LLM["answer_with_model · llm"]
```

Trace 信封保存身份、版本、来源和关联信息。Span 保存 `span_id`、`parent_span_id`、名称、类型、状态、起止时间及可选输入输出或元数据。子 Span 可以先于父 Span 完成，Collector 以稳定标识与内容指纹去重，冲突单独统计并拒绝覆盖。`refresh()` 在结束标记入库后核对期望数量、缺失父节点和环。采集中为 `collecting`，证据不足为 `partial`，可出现 `complete`、`empty` 或 `missing`。在线抽样先跳过 `collecting`，避免单个先到的 Tool Span 触发误判。采集已结束但不完整的样本仍可能进入异常抽样，缺失字段应保留 `unknown`。

ExecutionRecord 汇总一轮运行的输出、执行状态、指标和评分可用字段，Trace 保留调用层级和来源。`TrialCapture.freeze()` 对已配置 SDK 的 Agent 做一次至多约 650 ms 的证据等待，然后封存本轮快照。在线抽样经 `OnlineCenter.enqueue()` 固定归一记录和证据引用。晚到事件进入实时轨迹，历史分数用原快照解释，操作者可显式选择同 Trial 的另一快照重评分。

```mermaid
flowchart LR
    Turn["TrialCapture.headers · 按 turn 预留 Trace"] --> Merge["HTTP 事件 / SDK 批次归并"]
    Merge --> Freeze["TrialCapture.freeze → TraceStore.snapshot"]
    Freeze --> Record["bind_snapshot · trace_snapshot_id / trace_refs"]
    Record --> Score["Backend.score_case"]
    Score --> Explain["explainability.project_check · 证据路径"]
    Explain --> Span["报告跳转固定快照的 Span"]
    Merge --> Live["迟到证据更新实时 Trace"]
```

失败 Rubric 可引用 `trace_spans[i]` 或旧轨迹事件，解释层把字段路径映射成可跳转的 `trace_id`、`span_id` 和快照引用。只有输出字段证据时，页面展示观测值及可用的 Trace 上下文。SDK 默认保护参数、返回值和异常详情，Collector 再校验上传身份和关联，移除敏感字段与已知密钥。可选 I/O 采集需要明确的数据授权和边界。 [Trace 验收与配置](docs/trace-center-verification.md) · [Trace 协议](sdk/python/docs/protocol-v1.md) · [解释层](project_b/explainability.py)

## 8. Evaluator 中心

从业务目标开始拆解标准。例如「FAQ 回复需来自实际检索文档」可以用 `output.source_id` 与期望出处做确定性比较。语义是否忠实可单独定义 Judge 检查。延迟可记录为诊断项，权限检查可作为高风险门禁。`must_pass` 和 `high_risk` 参与门禁，`diagnostic` 供排查。工作台保留结果、检索、证据、过程、可靠性、效率和安全七个维度。

```mermaid
flowchart TD
    Goal["业务目标"] --> Metric["Metric · result / evidence / efficiency 等"]
    Metric --> Rubric["Rubric · check_id、分类、适用 Case、证据路径"]
    Rubric --> Grader["Grader · checks.evaluate / Judge.evaluate"]
    Rubric --> Version["EvaluatorCenter · version_id、rubrics、snapshot_hash"]
    Version --> Run["apply_to_suite · 离线评分输入"]
    Version --> Online["online_policy.evaluator · 在线评分输入"]
```

| 判定 | 含义 |
| --- | --- |
| `pass` | 实际证据符合检查。 |
| `fail` | 实际证据违反明确标准。 |
| `unknown` | 缺少有效证据、可用参考或已启用语义裁判，或裁判请求/解析失败。 |
| `na` | 此检查不适用于当前 Case 或没有适用项。 |

确定性 Grader 根据声明式类型读取记录，例如 `equals`、`exists`、`lte`，支持从 `expected_ref` 取预期。LLM Judge 只对适用且有对应证据的 `judge` 检查发起显式配置的请求，`Judge.evaluate()` 处理返回判定及用量，支持声明图片引用。当前独立在线抽评和校准运行确定性评分，离线 Run 和重评分可启用 Judge。

```mermaid
flowchart LR
    Evidence["ExecutionRecord 或在线证据快照"] --> Skips{"适用性与证据检查"}
    Skips -->|不适用| NA["na"]
    Skips -->|缺少所需证据| Unknown["unknown"]
    Skips -->|确定性类型| Rule["checks.evaluate"]
    Skips -->|适用 judge 且离线已启用| Judge["Judge.evaluate"]
    Skips -->|judge 未启用| Unknown
    Rule --> Status["四态 CheckResult"]
    Judge --> Status
    Status --> Gate["gate_status · 必过与高风险"]
```

```mermaid
stateDiagram-v2
    state "草稿" as Draft
    state "已发布冻结" as Published
    [*] --> Draft: EvaluatorCenter.create
    Draft --> Draft: PATCH versions/{version_id}
    Draft --> Published: EvaluatorCenter.publish
    Published --> Draft: 从 parent_version_id 派生
```

```mermaid
flowchart LR
    Auto["既有自动评分和证据"] --> Queue["离线选择检查或在线复核待办"]
    Queue --> Human["查看同一证据，提交 status / reason / reviewer"]
    Human --> Save["EvaluatorCenter.review · 追加独立人工判定"]
    Save --> Sample["专家确认 → calibration_sample"]
```

```mermaid
flowchart LR
    Sample["校准集 · 固定证据和人工参考"] --> Compare["POST /api/v1/evaluator-center/calibration/compare"]
    Version["候选或已发布 EvaluatorVersion"] --> Compare
    Compare --> Grade["EvaluatorCenter.calibrate · 同证据评分"]
    Grade --> Matrix["人机一致、人人一致与混淆矩阵"]
    Matrix --> Iterate["修订草稿并重新校准"]
    Iterate --> Version
```

人工判定与原自动判定分别保存，在线 `unknown` 可以产生复核待办，评测员也可手动提交。专家确认样本时冻结参考判断及证据。人人一致比较同一样本下不同评测员的结论，人机一致比较确定性自动结果和专家参考，展示四态矩阵、仅 pass/fail 的一致率和错判分布。校准集能复现已知误判，代表性取决于样本覆盖。重新评分读取原 Run 的 ExecutionRecord 和快照，只改变评分输入，产生单独的 Run 与报告。 [Evaluator 契约及校准](docs/evaluator-center.md) · [评分入口](project_b/service.py)

## 9. 评测执行中心

一次「开始评测」会生成一个 Run。用户选择模式、Suite 版本、Agent 配置版本（HTTP 模式）、重复数、Evaluator 和 Judge 选项。旧 RuleVersion 与独立 Evaluator 的选择规则由 API 校验。`app.js` 由表单收集参数，通过 `api()` 提交，`followRun()` 追踪运行状态。

| 步骤 | 真实接口与数据 |
| --- | --- |
| 1. 提交配置 | `POST /api/v1/runs`，Case 中心发布入口走 `POST /api/v1/case-center/runs`。提交带 `Idempotency-Key`。 |
| 2. 校验 | `web.versioned_api() → api.dispatch() → Backend.start()`。校验模式、Suite 状态、数据量、重复数和配置。 |
| 3. 固定版本 | `Backend.start_external()` 取精确 Agent 配置，`selected_evaluator() / apply_to_suite()` 解析评分标准，`configure_judge()` 检查独立模型配置。 |
| 4. 展开试次 | `execution_plan()` 或 `prepare_records()` 按启用 Case 和轮次构造计划或记录。`Backend.work()` 开始处理每条时分配 Trial ID 并记录事件。 |
| 5. 落盘接单 | `Backend.begin() → create_run()` 原子提交 Run 目录，写入 `request.json`、`suite.json`、`job.json`、`status.json` 等并返回 `202` 与 Run ID。 |
| 6. 领取 | `Backend.dispatch() → RunQueue.claim()` 按创建顺序领取，外部调用前持久化 `running` 与 `started_at`。 |
| 7. 调用 Agent | `StageWorkers.execution` 运行 `runner.execute_case()`，通过 `SyncHttpAdapter` 或 `AsyncHttpAdapter` 发出请求。 |
| 8. 收集证据 | `TrialCapture.headers() / collect()` 关联 HTTP 结果；SDK 批次经 `TraceStore.ingest()` 合并。 |
| 9. 固定执行记录 | `TrialCapture.freeze()` 将证据快照绑定 ExecutionRecord。外部 Trial 在评分前写入 `executions/`；导入与 Fixture 在接单时保存记录。 |
| 10. 评分 | `StageWorkers.evaluation` 调 `Backend.score_case()`，确定性 Grader 与显式启用的 Judge 生成四态检查、维度与门禁结果。 |
| 11. 生成报告 | `Backend.work()` 保存 `cases/` 逐轮结果及最终记录，调用 `build_report() / render_report()` 写入 JSON 和 HTML，更新终态。 |
| 12. 推送进度 | `GET /api/v1/runs/{id}/events` 从接单时可订阅。前端 `streamRun()` 监听进度与完成事件，最终读取 `/api/v1/runs/{id}/report`。 |

```mermaid
sequenceDiagram
    participant UI as app.js
    participant API as api.dispatch
    participant B as Backend
    participant Q as RunQueue / Run 目录
    participant X as Execution Worker
    participant A as 外部 Agent / SDK
    participant T as TraceStore
    participant V as Evaluation Worker
    UI->>API: POST /api/v1/runs + Idempotency-Key
    API->>B: start → start_external 或 prepare_records
    B->>Q: begin → create_run，写快照、Job、回执
    B-->>UI: 202 + run_id
    UI->>API: GET /api/v1/runs/{id}/events
    B->>Q: dispatch → claim，写 running
    loop 每个 Case 的每一轮 Trial
        alt external_http
            B->>X: execute_case
            X->>T: TrialCapture.headers()
            X->>A: SyncHttpAdapter 或 AsyncHttpAdapter
            A->>T: POST /api/v1/traces
            A-->>X: HTTP 结果
            X->>T: collect() / freeze()
            X-->>B: ExecutionRecord + 快照引用
            B->>Q: 保存 executions/ 下的单轮记录
        else fixture、records 或 rescore
            Q-->>B: 已落盘记录
        end
        B->>V: score_case()
        V-->>B: 检查、门禁、证据
        B->>Q: 保存逐轮结果与事件
        API-->>UI: trial / evaluation / progress 事件
    end
    B->>Q: build_report / render_report，写 completed
    API-->>UI: run.completed
    UI->>API: GET /api/v1/runs/{id}/report
```

```mermaid
flowchart TD
    Begin["Backend.begin · 版本与输入落盘"] --> Queue["RunQueue.pending · 最多 64 等待"]
    Queue --> Claim["RunQueue.claim · 两个调度线程"]
    Claim --> Mode{"Backend.work · 是否外部 HTTP"}
    Mode -->|是| Execute["Execution Worker · execute_case"]
    Mode -->|已有记录| Score["Evaluation Worker · score_case"]
    Execute --> Save["持久化 ExecutionRecord / Trace 快照"]
    Save --> Score
    Score --> Build["逐 Trial 保存结果与进度"]
    Build -->|下一轮| Mode
    Build -->|全部处理| Report["build_report · 完成 Run"]
```

```mermaid
stateDiagram-v2
    [*] --> queued: Backend.begin
    queued --> queued: 重启后保留未领取 Job
    queued --> running: RunQueue.claim
    running --> completed: 报告写入完成
    running --> failed: Run 级异常或 JOB_CONTEXT_UNAVAILABLE
    running --> failed: 重启标为 INTERRUPTED
    completed --> [*]
    failed --> [*]
```

| 模式 | 执行边界与适用场景 |
| --- | --- |
| `external_http` | 通过平台注册的实际外部接口执行。一次 Run 可对同一用例独立执行 1–10 轮，最多 200 次执行。 |
| `fixture` | 填入 Case 的模拟记录模板，校验评分、报告、回归界面等。 |
| `records` | 导入已有实际 ExecutionRecord，每个 Case 与 `repeat_index` 对应一条记录。 |
| `rescore` | `POST /api/v1/runs/{id}/rescore` 或 Evaluator/迭代入口创建新 Run，读取原记录及 Trace 快照，只走评分阶段。重新执行则提交新 HTTP Run 并产生新的外部调用。 |

平台用请求指纹和持久化回执保护接单，同键同请求可重放回执，同键异请求返回冲突。Queue 满返回 `409 RUN_BUSY`，该请求未接单。外部请求失败通常落在对应 Trial，后续 Trial 可以继续。Run 的 `completed` 表示报告流程完成，质量仍看逐轮判定。

停机时，未领取的 Job 保留排队。重启恢复时重新解析冻结配置、凭据及 Judge，并校验上下文。已领取 Run 可能已经向外部提交写操作，中断时无法确定外部副作用是否发生，故 `recover_runs()` 将其置为 `failed / INTERRUPTED`，保留既有执行证据和任务 ID，供人工检查后决定是否发起新 Run。平台接单的幂等键与外部系统自己的业务幂等各有职责。 [队列与恢复](docs/job-queue.md) · [运行 API](docs/api-contract.md#运行与历史)

## 10. 报告与归因中心

`reports.build_report()` 从逐轮结果生成 `summary`、七维分布、Case 通过率、重复观测、缺失证据、Agent 与 Judge 开销。`render_report()` 生成自包含 HTML。归因页可以从旧报告重算 `task_metrics`，旧报告继续保留原样。报告从 Run → Case → Trial → 维度 → Check 下钻，通过 `GET /api/v1/runs/{id}/cases/{case_id}/explanation` 显示目标、预期、实际、原因和证据路径。失败项可跳到固定快照中的 Span。

| 指标 | 示例与口径 |
| --- | --- |
| 执行完成与任务完成 | 两道题各跑两轮，全部返回 HTTP 业务结果，报告可记录 4 次执行完成。`task_completion` 另检查这 4 次执行的 `result` 维度。HTTP 完成与业务标准通过分别记录。在线业务完成率仅按已核实 Outcome 计，例如 3 个核实样本中 2 个完成则为 2/3。 |
| 通过率与可判定覆盖率 | 四个结果为 `pass, fail, pass, unknown` 时，通过率为 2/3，可判定覆盖率为 3/4。`na` 从两项分母排除。报告会分别显示 Check、Case 和结果维度口径。 |
| Pass@k 与 Pass^k | 按每个 Case 的前 k 轮。A 为 `pass, fail`，B 为 `pass, unknown`。`Pass@2` 两组都已知至少成功一次，通过率为 2/2，覆盖率也为 2/2。`Pass^2` 中 A 已知失败，B 未知，通过率为 0/1、覆盖率为 1/2。一组缺少前 k 轮中的任一轮时记为未知。 |
| 耗时、Token、成本 | Agent 可映射提供方用量。报告分开统计 Agent、HTTP 与 Judge 指标。若 4 次执行只观测到 3 次 Token，则列出观测数及极值，总量为空。Judge 的成本由有效用量和费率估算，保留币种。 |

`report_metrics.task_metrics()` 只纳入 `submitted` 和 `external_http` 记录，排除 Fixture。隔离的外部 HTTP Mock 和导入数据仍需按来源解释，实际数据范围决定可靠性结论。

归因由 `AttributionCenter.create()` 绑定 Run/Case/轮次/Check 或在线 Evaluation/Check。系统基于失败维度提供排查方向，人工核实证据后用 `review()` 记录意图、规划、Skill 路由、工具、检索/上下文、模型、环境、评测误判、覆盖不足等分类，证据不足时可明确标记。确认后调用 `POST /api/v1/attributions/{id}/case-candidate` 幂等回流，Case 审核员再决定是否纳入评测集。历史比较走 `GET /api/v1/comparisons`，按执行比较或同记录评分比较展示可比性、通过差异和证据变化。 [归因 API 与指标](docs/report-attribution-mvp.md) · [比较实现](project_b/regression.py)

## 11. 在线评测与监控中心

**在线观测**聚合真实调用的状态、时延与可用用量。**在线评测**对其中被选中的业务样本按固定标准评分。SDK 业务 Trace 用 `metadata.traffic_source=online` 标记，且不带 Run/Trial。运营人员也可验证并导入真实 ExecutionRecord。看板按时间、Agent、版本、环境、任务类型和模型/Skill/Tool 筛选，提供 Trace 或 Span 证据。

```mermaid
flowchart LR
    SDK["Agent / LLM / Skill / Tool Span"] --> Collector["POST /api/v1/traces"]
    Import["已核实 ExecutionRecord"] --> CollectRecords["POST /api/v1/online-executions/import"]
    Collector --> Store["TraceStore"]
    CollectRecords --> Store
    Store --> Read["online_metrics.read_traces · 筛在线样本"]
    Read --> Metric["monitoring / health · 计算覆盖与指标"]
    Metric --> API["GET /api/v1/monitoring/dashboard"]
    API --> UI["在线监控看板"]
```

`online_metrics.health()` 对已观测耗时计算 P50/P95/P99（排序后线性插值），对已知成功或失败的调用计算异常率，失败含 error、timeout、cancelled。Token 只汇总明确的用量，成本要求可用数据和同币种，指标随覆盖率呈现。Agent、LLM、Skill 和 Tool 的调用成功与已核实的业务完成分别统计。未观测字段显示为空。

在线策略通过 `POST /api/v1/sampling-policies` 配置 `all`、`random` 或 `anomaly`。服务按条件过滤，使用业务样本 ID 和策略修订的稳定哈希做比例抽样，以小时/日配额及队列容量控制评分量。异常可来自失败、部分证据或足够样本下的高延迟。策略指定已发布 Suite 及启用 Case，也可绑定已发布 `evaluator_version_id`，服务保存标准快照。依赖参考答案的 Rubric 需要对应业务样本的参考。`OnlineCenter.sample()` 跳过仍在采集的任务，`enqueue()` 固定证据并去重，`work_one()` 消费确定性评分任务。

```mermaid
flowchart LR
    Traces["已授权的 online Trace / 导入记录"] --> Ready{"任务仍在 collecting?"}
    Ready -->|是| Wait["等待后续扫描"]
    Wait --> Ready
    Ready -->|否| Pick["OnlineCenter.sample · 过滤、抽样与配额"]
    Eval["发布的 Suite / 可选 EvaluatorVersion"] --> Pick
    Pick --> Queue["enqueue · 按策略修订和证据去重"]
    Queue --> Score["work_one → scoring · 固定快照"]
    Score --> Result["GET /api/v1/online-evaluations/{id}"]
    Result --> Review["自动 unknown 或手动提交复核"]
    Result --> Case["失败或告警样本回流 Case 候选"]
```

```mermaid
sequenceDiagram
    participant A as 在线 Agent
    participant T as TraceStore
    participant S as OnlineCenter.schedule_loop
    participant W as OnlineCenter.work_one
    participant U as Evaluator 工作台
    A->>T: POST /api/v1/traces（含结束标记）
    S->>T: read_traces / group_tasks
    S->>S: sample，跳过 collecting、检查配额
    S->>W: pending 评分任务与固定证据
    W->>W: scoring → rubrics 和 quality
    opt unknown 自动待审或操作者提交复核
        W-->>U: 在线复核待办
        U->>U: EvaluatorCenter.review / calibrate
    end
```

阈值规则按已结束时间窗口检查最小样本量、比较符、连续触发窗口数和冷却时间。事件保存发生时的证据，可确认、恢复、关闭或回流。巡检按周期或手工触发主动执行已发布评测集，使用相同离线队列，记录 Run ID 与报告。巡检流量与被动监控样本分开。在线人工复核从评测详情进入 Evaluator，可将确认结果纳入校准集。

```mermaid
flowchart LR
    Checks["OnlineOperations.check_rules · 已结束窗口"] --> Trigger{"样本与连续触发条件满足?"}
    Trigger -->|触发| Event["OnlineOperations.signal · 写告警和证据"]
    Event --> Inspect["GET /api/v1/monitoring/alerts/{id}"]
    Inspect -->|确认或关闭| History["告警状态及操作历史"]
    Inspect -->|case-candidate| Candidate["OnlineCenter.alert_candidate"]
    Candidate --> Review["CaseCenter.review · 审核入库"]
```

阶段二验证使用本地独立 FAQ Agent 的合成业务输入和真实方舟模型、受控在线样本及告警。生产流量规模和长期运行表现待单独验收。 [在线验收](docs/online-evaluation-monitoring-verification.md) · [阶段二集成验收](docs/stage2-integration-acceptance.md)

## 12. 迭代中心

两条闭环分别控制 Agent 执行和评测器标准。Agent 迭代固定数据集、评分标准、环境与轮次，只修改 Agent 版本并重新执行。Evaluator 迭代固定原 ExecutionRecord、Trace 快照、环境、适用 Case 和人工校准标签，只修订评分规则。若两边同时改动，同一通过率变化可能来自实际执行改进、标准变宽或证据变化。

```mermaid
flowchart TB
    Bad["失败 Rubric / Bad Case"] --> Attr["AttributionCenter · 确认证据与根因"]
    Attr -->|执行问题| AgentChange["IterationCenter · Agent 候选方案"]
    Attr -->|误判或覆盖缺口| EvalChange["EvaluatorCenter · 人工评测与校准样本"]
    AgentChange --> Run["同 Suite / Evaluator / 环境的两个独立 HTTP Run"]
    EvalChange --> Replay["candidate-rescore · 同 ExecutionRecord / Trace"]
    Replay --> Calibration["EvaluatorCenter.calibrate · 固定校准样本"]
    Run --> Compare["IterationCenter · 比较与人工审核"]
    Calibration --> Compare
    Compare -->|Agent 候选| Maintainer["外部 Agent 维护者执行后续发布"]
    Compare -->|Evaluator 候选| Release["显式 release · 发布已校准的版本"]
```

### 闭环一 · Agent 迭代

从已完成基线的失败 Case 和 Rubric 选择目标，可绑定已确认归因。维护者登记 Prompt、Skill 或工具调整方案并部署候选，注册同 Agent 的新配置版本。以相同 Suite、Evaluator、轮次和显式 `environment_id` 独立跑候选。`iteration_center.assess()` 核对可比性、目标失败是否修复、新增失败和必过证据缺口，人工决定通过或驳回。保持覆盖多条核心功能和安全门禁的回归集，可以发现局部修复引入的退化。

```mermaid
sequenceDiagram
    participant H as Agent 维护者
    participant A as AttributionCenter
    participant R as AgentRegistry
    participant B as Backend
    participant I as IterationCenter
    H->>A: 核实并确认失败归因
    H->>I: POST /api/v1/iterations（kind=agent）
    H->>R: 部署候选后 POST /api/v1/agents/{id}/versions
    H->>B: POST /api/v1/runs（固定 Suite / Evaluator / 环境）
    B-->>H: 候选报告与证据
    H->>I: POST /api/v1/iterations/{id}/compare
    I-->>H: 目标修复、新失败、证据缺口
    H->>I: POST /api/v1/iterations/{id}/review
```

阶段二 Agent 候选版本回归通过独立 HTTP Mock 验证。真实 Agent 新版本的独立执行与固定标准回归待验收。

### 闭环二 · 评测体系迭代

从原自动结论和证据中识别误判，人工复核后冻结校准样本和参考判断。Eval 草稿可以改 Rubric 的断言、证据路径、门禁分类，或选择已有 Grader 类型。若要改变评分引擎的算法，需要代码版本和独立验证。`candidate-rescore` 使用已完成 Run 的证据试评草稿；比较核实归一执行记录指纹、标准变化及匹配的校准快照。人工审核通过后，`release` 还校验草稿内容是否与通过的试评及校准一致，随后显式发布。

```mermaid
sequenceDiagram
    participant H as 评测员
    participant E as EvaluatorCenter
    participant I as IterationCenter
    participant B as Backend
    H->>E: reviews / calibration/samples
    H->>E: 创建或编辑 Evaluator 草稿
    H->>I: POST /api/v1/iterations（kind=evaluator）
    H->>I: POST /api/v1/iterations/{id}/candidate-rescore
    I->>B: rescore（同 ExecutionRecord 和 Trace 快照）
    B-->>H: 候选评分报告
    H->>E: calibration/compare（固定样本与人工标签）
    E-->>H: 校准结果和 snapshot_hash
    H->>I: compare → review
    H->>I: release
    I->>E: 发布审核通过且快照一致的版本
```

Human-in-the-Loop 承担事实核实、标注、门禁审核和发布决策。工作台中的 Agent 候选审核与外部部署是两个动作。Evaluator 审核与发布也各有 API，未通过时保留历史供复盘。 [迭代契约](docs/iteration-center.md) · [阶段二验证证据](docs/stage2-integration-acceptance.md)

## 13. 基础设施与工程化设计

| 机制 | 问题与取舍 | 如何工作 |
| --- | --- | --- |
| FastAPI 和统一错误 | 工作台、Collector 与进度流共享请求边界，业务校验仍可独立演进。 | `create_app()` 管生命周期和同源检查，`api.dispatch()` 分发同步业务。`error_response()` 返回 `error.code/message/details`、`request_id` 与 `X-Request-ID`，数据库错误映射为 503。 |
| 配置管理 | 同一代码需适配本地文件、数据库及不同 Agent，凭据需要独立轮换。 | `Settings` 从 `PROJECT_B_` 环境读取运行配置，`load_local_env()` 支持本机 `.env`。Agent、Collector 和模型分别从凭据环境引用读取。 |
| PostgreSQL、本地持久化与 Alembic | Trace 和在线评测需要按组合条件查询和事务更新。离线历史 Run 继续沿用可读文件格式。 | `database.py` 提供 PostgreSQL 仓储，`0001_centers` 管 schema。本地 `Catalog` 和 `store` 管版本、目录锁、原子写入及重启读回。 |
| 队列、Worker 与小规模并发 | 接单和长时 HTTP/评分解耦，慢执行与评分各自消耗自己的线程。 | `RunQueue` 持久化接单。两个调度槽、一个执行线程与一个评分线程允许不同 Run 的阶段交错。同一 Run 的轮次顺序执行。 |
| 幂等与故障恢复 | 双击、网络重试及进程退出都可能重复处理请求。 | 保存接单指纹与回执，提交目录原子可见，领取后先写状态。重启只自动恢复未领取的有效 Job，记录已领取中断及异步任务 ID。 |
| SSE | 用户需要及时看见排队、执行、评分和终态，历史事件需要可恢复。 | `run_progress.event()` 随状态保留最近 128 条事件，`run_events()` 推送游标与心跳，超出历史范围发 `progress.reset`，前端可改用轮询。 |
| 数据保护 | Trace 和报告可能带敏感请求数据，采集范围由业务授权决定。 | 优先使用工作台回环及同源限制，Collector 以 Agent 专用凭据校验，SDK 默认关闭 I/O 采集、保护异常详情，Collector/映射层清理敏感字段和已知密钥。 |
| Compose 与健康检查 | 本机启动需要稳定的数据库 schema 和可确认就绪状态。 | PostgreSQL 健康后运行 `migrate`，迁移完成才启动 `api`。`/health/live` 检查服务响应，`/health/ready` 检查 Backend 是否开放及配置的数据库连接和 schema。 |

[基础设施验收](docs/infrastructure-verification.md) · [后端架构与运行文件](docs/backend-architecture.md) · [目标规格](docs/infrastructure-spec.md)

## 14. 端到端案例演示

阶段二采用火山方舟豆包驱动的 FAQ Agent。模型根据虚构校园资料回答图书馆和 IT 服务台问题。下面按工作台操作串联实际验证与可复现入口。

1. **注册 Agent。** 启动 FAQ 进程，`--print-config` 生成 `reference-faq-agent` 的配置，导入「Agent 管理」。
2. **发布评测集。** 在 Case 中心导入 `faq-suite.json`，保留两道 Case 和出处检查，发布精确 Suite 版本。
3. **发布 Evaluator。** 创建草稿，将出处和回复检查编为 Rubric，发布后供离线与在线选择。
4. **发起离线评测。** 使用 HTTP 模式运行两题，可先保持 Judge 关闭。验收另有离线 Judge Run 验证文本评审。
5. **查看报告与 Trace。** 打开 Trial，核实 HTTP 输出及 `answer_faq → grounded_faq → lookup_faq / answer_with_model` 证据。
6. **产生业务样本。** 调用 `POST /api/answer`，省略 Run/Trial 请求头。使用经授权的示例输入输出采集供在线评分。
7. **抽评与告警。** 在在线策略选择对应 Agent、`reference-faq` 任务类型及已发布评测标准；设置可复现的小样本 P95 阈值并等待窗口结束。
8. **确认 Bad Case 归因。** 验收样本因正文未复述出处标识而失败。由评测员对照结构化 `source_id`、Trace 与业务标准确认评测误判。
9. **审核候选。** 确认失败归因，回流 Case 中心后批准样本，供后续评测集版本复用。
10. **人工复核与校准。** 保存原自动结果和人工判断，以同一证据及人工标签建立校准样本。
11. **修订并重评分。** 派生 Evaluator 草稿，按业务契约检查 `output.source_id`，在已有离线记录上试评，复用原始执行与 Trace。
12. **比较、审核、发布。** 绑定候选重评分与校准结果，经人工审核后显式发布，同一在线 Trace 再抽评。单条固定校准样本的人机一致从 0/1 到 1/1，样本数量决定可解释的范围。

```mermaid
sequenceDiagram
    participant H as 操作者与评测员
    participant C as AgentRegistry / CaseCenter
    participant E as EvaluatorCenter
    participant B as Backend / StageWorkers
    participant F as 豆包驱动 FAQ Agent
    participant T as TraceStore
    participant O as OnlineCenter
    participant A as AttributionCenter
    participant I as IterationCenter
    H->>C: 注册 Agent，发布 FAQ Suite
    H->>E: 创建并发布 Rubric 版本
    H->>B: POST /api/v1/runs
    B->>F: HTTP 执行两条 FAQ
    F->>T: SDK Span 与结束标记
    B->>T: TrialCapture.freeze
    B-->>H: SSE 完成、报告与证据
    H->>F: POST /api/answer（独立业务样本）
    F->>T: SDK 标记 online
    O->>T: 读取已采集证据
    O-->>H: 在线抽评失败与 P95 告警
    H->>A: 核实输出、Rubric 和 Trace 后确认归因
    A->>C: case-candidate，人工审核入库
    H->>E: 在线复核、加入校准集、修订草稿
    H->>I: candidate-rescore
    I->>B: 复用原 ExecutionRecord 和快照
    H->>E: 对比固定校准样本
    H->>I: compare / review / release
    I->>E: 发布审核通过的 Evaluator
    H->>O: 用修订标准再次评估同一在线样本
```

真实 Run `a8b1ab5bd4e44ae6b0605d404b8b74af`、在线 Evaluation `11e42688ae544d7e86240475825277ac`、重评分 Run `cb6be03e4b874e8b9ad58d1bb2c098b4` 的证据及历史请求记录汇总在验收文档。公开仓库提供复现输入与脚本，运行 ID 对应当时验收实例的数据。 [实际验收记录](docs/stage2-integration-acceptance.md) · [FAQ Agent 操作手册](examples/external_agents/README.md)

## 15. 项目目录结构

```text
project_b/                             # FastAPI 及评测业务
examples/
  seven_dimensions/server.py           # 本机 Uvicorn 启动入口
  seven_dimensions/web/project-b/       # 工作台页面与各中心脚本
  external_agents/                      # 模型驱动 FAQ Agent、套题及契约测试
  mock_agents/                          # 独立购物 Mock 与 Trace 示例
sdk/python/                            # 独立 Python Agent SDK、协议、测试
skills/project-b-agent-integration/    # 面向编程助手的接入指引
migrations/versions/0001_centers.py    # Trace / Online PostgreSQL schema
tests/                                 # 后端工作流、恢复、Chrome 回归
docs/                                  # 架构、API、数据模型、设计及历史验收
compose.yaml                           # postgres、migrate、api 和持久化卷
Dockerfile                             # 单实例工作台容器
```

| 文件 | 所属层与职责 |
| --- | --- |
| `web.py` / `api.py` | 接入层。应用生命周期、静态页面、鉴权边界与 SSE；版本化业务路由。 |
| `settings.py` / `database.py` / `store.py` | 基础设施。环境配置、PostgreSQL 仓储、目录锁、原子写入及中断恢复。 |
| `agent_registry.py` / `agent_adapters.py` / `agent_http.py` / `mapping.py` | Agent 接入。配置历史、协议适配、HTTP 传输和安全映射。 |
| `case_center.py` / `catalog.py` / `data.py` / `case_generation.py` | Case 中心。发布/候选、版本仓储、领域归一、可选模型辅助。 |
| `trace_api.py` / `trace_protocol.py` / `trace_store.py` / `trace_integration.py` | Trace 中心。Collector/查询协议、数据边界、归并快照、Trial 取证。 |
| `evaluator_center.py` / `checks.py` / `assertions.py` / `judge.py` | Evaluator 中心。版本与校准、评分聚合、确定性断言、语义裁判。 |
| `service.py` / `jobs.py` / `runner.py` / `records.py` / `run_progress.py` | 执行中心。接单和重评分、队列与 Worker、HTTP 执行、记录规范化、进度。 |
| `reports.py` / `report_metrics.py` / `explainability.py` / `attribution.py` / `regression.py` | 报告归因。输出报告、结果口径、证据解析、人工归因和比较。 |
| `online_service.py` / `online_policy.py` / `online_metrics.py` / `online_operations.py` | 在线中心。抽评任务、策略冻结、观测计算、告警和巡检。 |
| `iteration_center.py` / `iteration_api.py` | 迭代中心。回归条件、草稿试评、审核、发布与路由。 |
| `sdk/python/src/project_b_agent_sdk/client.py` / `exporter.py` | Agent 进程中的装饰器、上下文与后台批量发送。 |

除单列 SDK 文件外，表中 Python 模块均位于 `project_b/`。 [后端架构](docs/backend-architecture.md)

## 16. 快速启动与使用指南

### 本机工作台

要求 Python 3.10+。以下命令在仓库根目录的 PowerShell 执行，推荐在独立 Python 环境安装。首次启动可使用空数据目录，Trace 与在线数据默认写入本地 SQLite。

```powershell
python -m pip install -r requirements.txt
python examples/seven_dimensions/server.py --port 8765 --project-b-data reports/stage2-demo
```

打开 [工作台](http://127.0.0.1:8765/) 或检查 [就绪接口](http://127.0.0.1:8765/health/ready)。省略参数时默认使用端口 `8765` 及 Git 忽略的 `reports/project_b`，也可用 `PROJECT_B_PORT` / `PROJECT_B_DATA_DIR` 指定。

### Compose 与 PostgreSQL

使用 Docker Compose v2，在本机 Git 忽略的 `.env` 注入自选 `PROJECT_B_POSTGRES_PASSWORD`，从仓库根运行。Compose 的 `migrate` 会自动运行 Alembic。

```powershell
docker compose up -d --build --wait
Invoke-RestMethod http://127.0.0.1:8765/health/ready
```

也可给本机进程注入 `PROJECT_B_DATABASE_URL`，值为 `postgresql+psycopg://用户@主机:端口/数据库` 形式的实际 DSN，密码通过本机凭据配置提供。先执行 `python -m alembic upgrade head`，再启动同一个工作台命令。`alembic.ini` 与 Compose 共用迁移版本。

迁移已有 SQLite 数据时先停止源工作台，在配置好目标数据库和 schema 后执行下列命令。先确认 dry-run，再使用独立备份目录执行正式导入。离线 JSON 和报告仍由原数据目录提供。

```powershell
python -m project_b.migrate_centers --source reports/project_b --dry-run
python -m project_b.migrate_centers --source reports/project_b --backup-dir reports/centers-backup
```

### 第一次评测 · 本地购物 Mock

另开终端启动独立 Mock。

```powershell
python examples/mock_agents/shopping_agent_server.py --port 8787
```

在第三个终端生成注册 JSON，选择一种配置即可。

```powershell
python examples/mock_agents/configure.py --port 8787 --adapter sync_http
python examples/mock_agents/configure.py --port 8787 --adapter async_http
```

在「Agent 管理」粘贴注册 JSON，使用「开始评测 → 导入套题」选择 [购物套题](examples/mock_agents/shopping-suite.json)。选择外部 Agent HTTP、刚注册的版本及相应测试集，Judge 关闭后发起。等待完成并打开报告，再查看单题执行轨迹。使用 Case 中心管理题库时，先发布 Suite 再从该入口运行。

### SDK 与真实模型 FAQ Agent

在 Agent 环境安装 `python -m pip install ./sdk/python`。工作台进程设置 `PROJECT_B_TRACE_KEY_REFS` 为 Agent ID 到环境变量名的 JSON 映射，例如 `{"reference-faq-agent":"PROJECT_B_TRACE_REFERENCE_FAQ_KEY"}`，再注入对应专用 Collector 凭据。FAQ 进程设置相同的 `PROJECT_B_TRACE_API_KEY`、`PROJECT_B_TRACE_ENDPOINT=http://127.0.0.1:8765/api/v1/traces`、经授权的 `PROJECT_B_EXAMPLE_MODEL_ENDPOINT`（完整 `/chat/completions` URL）、`PROJECT_B_EXAMPLE_MODEL_NAME` 及适用的 `PROJECT_B_EXAMPLE_MODEL_API_KEY`。示例默认只监听回环。由 Compose 容器主动请求运行在宿主机的 Agent 时，需使用从容器可达且符合出站限制的端点；以下回环示例配合本机启动方式。

```powershell
python examples/external_agents/faq_agent.py --port 8788
```

在另一终端执行 `python examples/external_agents/faq_agent.py --port 8788 --print-config` 生成注册 JSON。`GET http://127.0.0.1:8788/health` 检查进程状态。实际执行才向模型发起请求，先落实模型端点、请求量和费用授权。在线 FAQ 抽评需经授权对合成样本启用 `PROJECT_B_EXAMPLE_CAPTURE_IO=1`，具体输入和流程见[参考 Agent 手册](examples/external_agents/README.md)。

平台端的 Judge 凭据与 FAQ Agent 模型独立，使用本机 `PROJECT_B_JUDGE_API_KEY`，可配 `PROJECT_B_JUDGE_BASE_URL`、`PROJECT_B_JUDGE_MODEL`、`PROJECT_B_JUDGE_API`。默认配置为方舟 `responses` 和 `doubao-seed-2-1-lite-260915`，工作台普通 Run 默认关闭裁判。Case 辅助生成使用独立的 `PROJECT_B_CASE_GENERATOR_BASE_URL`、`PROJECT_B_CASE_GENERATOR_MODEL`、`PROJECT_B_CASE_GENERATOR_API_KEY` 和可选 `PROJECT_B_CASE_GENERATOR_API`。凭据留在进程环境或本机 `.env`。 [API 契约](docs/api-contract.md) · [SDK 安装说明](sdk/python/README.md)

### 自动化测试

```powershell
python -m pip install -r requirements.txt
python -m pip install ./sdk/python
python -m unittest discover -s tests -v
python -m unittest examples.external_agents.test_reference_agent -v

Push-Location sdk/python
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -v
Remove-Item Env:PYTHONPATH
Pop-Location

node tests/test_external_ui.mjs reports/stage2-external-browser
node tests/test_online_ui.mjs reports/stage2-online-browser
```

浏览器测试需要 Node.js 22+ 和 Chrome，可通过 `PROJECT_B_TEST_PYTHON` 选择已有 Python 解释器。两组脚本使用自己的临时浏览器配置、工作台数据和本地 Mock。测试命令在该环境执行即可，凭据无须配置。 [测试与浏览器记录](docs/stage2-integration-acceptance.md#自动化及浏览器记录)

## 17. 项目成果与当前边界

| 证据 | 已验收范围 |
| --- | --- |
| 工作台 84 项、SDK 28 项、参考 Agent 6 项测试 | 阶段二集成验收通过。本次文档重构按相同代码基线复跑，三组计数一致。 |
| Chrome 功能走查 | 阶段二走查 10 个入口及 390 px 视口。本次复跑同步/异步 Mock、Case/Trace、在线评分与人工复核、告警、巡检及隔离实例重启脚本。 |
| 真实豆包驱动 FAQ | 两次离线 Agent、一次在线 Agent、一次离线文本 Judge，均 HTTP 200。验收使用合成业务样本，记录 Token 与费率估算。 |
| PostgreSQL 16 / Compose / Alembic | 阶段二验收完成实际迁移与运行。容器重建前后报告、执行记录、Trace 和在线评分四份响应 SHA-256 一致，历史报告及执行记录各四份可读。本次在隔离 Compose 实例复验迁移、就绪和 API 重启前后的八个读入口。 |
| 任务恢复 | 测试强制中断后未领取 Job 恢复执行，领取中的 Run 标为 `INTERRUPTED`，对应外部 POST 保持一次。 |
| 双闭环 | 真实保存证据用于归因、Case 审核、Evaluator 试评、校准和发版。Agent 新配置回归与人工审核经独立 HTTP Mock 验证。 |

**仍待单独验证**的是生产规模流量、真实 Agent 新版本回归、图像 Judge 和真实云账单。**暂缓实现**的范围包括离线主数据全面迁移 PostgreSQL、多实例队列租约与自动接管、已领取任务自动续跑、离线 Run 取消、完整对象存储与多租户权限。当前上线形态为本机或受控环境的单实例，在线抽样由确定性 Grader 执行。 [集成验收记录](docs/stage2-integration-acceptance.md) · [基础设施验收](docs/infrastructure-verification.md) · [历史验收记录](docs/phase1-verification.md) · [Explainability 验收](docs/explainability-verification.md)

## 18. 技术设计亮点

| 设计 | 实际难点与做法 | 当前局限 |
| --- | --- | --- |
| HTTP + SDK 双通道 | 调外部 Agent 的接口和内部取证往往是独立能力。Adapter 统一同步/异步过程，SDK 通过请求头补齐细粒度上下文。 | 外部服务仍需配置真实协议，细粒度证据依赖 Agent 埋点和授权。 |
| 统一 Trace / Span | 子 Span 先结束、重复投递和晚到数据会改变观察视图。Collector 按稳定 ID 归并，完整性检查和 Trial 快照固定评分视角。 | 离线采集等待有界，证据可能部分到达。 |
| 版本与快照 | 异步队列期间题库和配置可能编辑。接单时冻结 Suite、Agent 配置和评分定义，评分引用固定执行证据。 | 远端 Agent 部署状态、环境与模型非确定性仍需独立控制。 |
| 执行与评分分离 | 慢外部调用与评分消耗不同资源。两个 Worker 池并行处理不同 Run 阶段，先落记录再评分。 | 单实例、小规模调度，已领取任务重启采用中断保护。 |
| SSE 实时进度 | 连接可能中断，浏览器仍需恢复本次运行上下文。游标、有界日志、心跳和轮询回退共同工作。 | 持久化窗口只留最近 128 条进度事件。 |
| 在线评测驱动 Bad Case | 有业务结果还需要参考与完整证据。抽评策略固定样本和版本，告警/失败携带原证据进入候选审核。 | 在线评分走确定性 Grader，尚无大规模生产流量验收。 |
| 人工复核与校准 | 自动评分可以错判，人工也会存在不一致。以独立标签和固定校准集计算四态一致率及错判矩阵。 | 当前校准为轻量确定性流程，代表性依赖样本和评测者。 |
| 双迭代闭环 | 同时改变 Agent 与评测器会混淆效果。固定评分做 Agent 回归，固定执行证据做 Evaluator 试评，分别人工审核。 | 真实 Agent 候选回归待独立验收，外部变更和部署由维护者执行。 |
