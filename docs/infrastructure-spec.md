# 项目 B：基础设施模块改造 SPEC

本文件保留 2026-12-09 收到的需求。代码进度及实测证据以 [基础设施验收](infrastructure-verification.md) 为准。末尾的目标图描述完整规格。

## 一、项目背景

项目名称：自进化 Agent 评测平台。

项目仓库：https://github.com/NeoSongNB/AI_Test_System

本次任务为阶段二基础设施专项改造，目标是将当前本地实验性质的评测工作台升级为具备可靠持久化、并发调度、故障恢复、权限管理及可观测能力的工程化评测平台。

开始开发前，必须阅读当前仓库代码及以下文档：

- README.md
- docs/backend-architecture.md
- docs/data-model.md
- docs/api-contract.md
- docs/phase2-spec.md
- docs/trace-center-spec.md
- docs/online-evaluation-monitoring-spec.md

以最新代码实现为准，不得将历史设计直接视为已完成功能。

## 二、改造原则

1. 继续采用模块化单体架构，不拆分微服务。
2. 保留现有 Agent 接入中心、Case 中心、Trace 中心、评测执行中心、报告中心和在线评测监控中心的业务逻辑。
3. 优先重构基础设施，不重复实现已有业务功能。
4. 保持已有 API、SDK 上报协议及前端核心交互兼容。
5. 所有关键数据必须可持久化、可追溯、可恢复。
6. 禁止使用模拟数据掩盖功能未实现的问题。
7. 暂不引入 Redis、Celery、Kafka、Kubernetes 等额外基础设施。

## 三、后端服务改造【P0】

### 3.1 Web 服务框架

将当前基于 Python 标准库 ThreadingHTTPServer 的 HTTP 服务迁移至 FastAPI。

采用以下技术：

- FastAPI：HTTP API。
- Pydantic：请求与响应数据校验。
- SQLAlchemy：数据库访问。
- Alembic：数据库版本迁移。
- Uvicorn：API 服务运行。

保留现有业务算法、Agent Adapter、Evaluator、Trace 协议和报告生成逻辑，禁止为了迁移框架重新编写已验证的业务功能。

保留 /api/v1 接口前缀及现有协议。

### 3.2 后端模块职责拆分

按以下职责组织代码，具体目录可结合现有结构调整：

- API 层：接口路由、参数校验、鉴权、响应处理。
- Application 层：业务用例编排、事务管理。
- Domain 层：Case、Agent、Trace、Evaluator、Run 等核心业务规则。
- Repository 层：数据库访问及持久化。
- Infrastructure 层：数据库、任务队列、对象存储、凭据管理。
- Worker 层：任务领取、执行、评测及故障恢复。
- Common 层：公共配置、异常、日志及工具。

禁止 API 层直接执行耗时 Agent 调用或操作数据库底层细节。

### 3.3 统一异常处理

建立统一异常处理机制，兼容现有 ApiError 响应格式。

异常分类：

- 参数校验异常。
- 资源不存在。
- 版本冻结冲突。
- 幂等冲突。
- 权限不足。
- 资源配额超限。
- Agent 调用失败。
- Evaluator 调用失败。
- 数据库或对象存储异常。
- 内部系统异常。

响应中包含稳定的错误码、可读消息及 request_id。

禁止向前端暴露内部堆栈、数据库连接信息和访问凭据。

### 3.4 统一配置管理

建立集中式 Settings 配置模块。

管理以下配置：

- 数据库连接及连接池。
- 对象存储连接。
- Worker 并发数量。
- Agent 调用超时。
- Evaluator 调用超时。
- 重试次数。
- 任务租约与心跳间隔。
- 数据保留期限。
- 日志等级。
- 模型与凭据引用配置。

启动时进行配置合法性检查。

禁止业务模块分散读取环境变量。

更新 .env.example，禁止提交真实凭据。

## 四、数据持久化改造【P0】

### 4.1 PostgreSQL 统一持久化

将当前 JSON 文件及 SQLite 业务存储迁移至 PostgreSQL。

重点检查：

- project_b/store.py
- project_b/service.py
- project_b/catalog.py
- project_b/agent_registry.py
- project_b/trace_store.py
- project_b/online_storage.py

统一设计 Repository 层。

根据现有数据模型完成以下数据的持久化：

| 模块 | 核心数据 |
|---|---|
| Agent 接入中心 | Agent、配置版本、环境版本 |
| Case 中心 | Case、Case Version、Dataset Version、候选 Case |
| Trace 中心 | Trace、Span、证据索引、证据快照 |
| 执行中心 | Run、Task、Trial、ExecutionRecord |
| Evaluator | 评测器、Rubric、评测结果、版本 |
| 在线评测 | 评测策略、在线任务、巡检记录、异常记录 |
| 人工评测 | 已有复核记录及后续扩展所需的数据引用 |
| 基础设施 | Job、幂等记录、事件、产物索引 |

表名与字段以现有业务模型为准，不得创建两套语义相同的数据模型。没有实际业务功能支撑的规划表暂不强制落地。

### 4.2 数据库设计要求

- 核心关联关系使用主键、外键与唯一约束。
- 灵活的配置快照、模型输出及扩展字段允许使用 JSONB。
- 时间统一使用 UTC 存储。
- 建立数据库迁移脚本，不得依赖应用启动时临时建表。
- 配置数据库连接池。
- 外部网络调用期间不得长期占用数据库事务或连接。
- 版本发布、运行创建、结果提交等关键操作必须保证事务一致性。

### 4.3 版本冻结与可复现性

创建 Run 时固定：

- Agent 版本。
- 运行环境版本。
- Case 和 Dataset 版本。
- Evaluator 和 Rubric 版本。
- 执行参数。
- 重复次数。

评测时固定 ExecutionRecord 与证据快照。

后续配置修改不得影响历史实验。

重新评分必须基于原始执行记录生成独立评测结果，不得覆盖旧报告。

对于外部 Agent 无法验证的运行时版本，明确标记其可复现性限制，不得宣称所有实验都能完全复现。

### 4.4 数据库索引与分页

为实际高频查询建立索引：

- Agent ID + 创建时间。
- Run ID + Trial ID。
- Trace ID + Span ID。
- Case ID + Version。
- 任务状态 + 可执行时间。
- 在线评测策略 ID + 创建时间。

列表查询采用数据库分页，不得先加载全部记录再进行 Python 分页。

Trace 大列表采用游标分页或具有稳定排序的分页机制。

结合真实查询使用 EXPLAIN ANALYZE 检查执行计划。

本阶段暂不引入数据库分库分表。

### 4.5 历史数据迁移

实现独立的历史数据迁移工具。

迁移来源：

- 原有 JSON 业务目录。
- traces.sqlite3。
- 在线评测 SQLite 数据库。
- 历史报告及执行记录。

要求：

- 迁移前生成备份。
- 保持原有业务 ID 和版本关联。
- 支持 dry-run。
- 支持重复执行并避免重复导入。
- 检查数据数量、关键字段及引用一致性。
- 迁移失败不得删除原始文件。
- 正式切换至 PostgreSQL 后，禁止新旧存储无控制地同时写入。

## 五、对象存储改造【P0】

### 5.1 存储职责

引入 MinIO 或其他 S3 兼容对象存储。

PostgreSQL 保存结构化业务数据与文件索引。

对象存储保存：

- 大体积 Trace 原始数据。
- Agent 生成的文件、图片等产物。
- 执行环境快照。
- 大体积执行证据。
- 导出的 JSON、HTML 评测报告。

小体积结构化结果可直接存储于 PostgreSQL，存储阈值可配置。

### 5.2 统一存储接口

定义 ObjectStorage 接口，统一支持：

- upload()
- download()
- get_metadata()
- create_presigned_url()
- delete()

对象存储实现与具体业务模块解耦。

支持通过配置切换 S3 兼容服务。

### 5.3 产物管理

数据库中的产物索引至少包含：

- artifact_id。
- 所属项目。
- 所属 Run、Trial 或 Trace。
- 存储对象 Key。
- 文件类型。
- 文件大小。
- SHA-256 校验值。
- 创建时间。
- 保留状态。

确保评测证据能够通过引用定位到对应产物。

禁止公开对象存储 Bucket。

下载必须先进行资源归属校验，再生成短时有效的下载链接或通过授权接口下载。

### 5.4 数据一致性

数据库与对象存储之间不存在天然的统一事务。

采用待上传、可用、失败等状态管理产物。

上传和校验成功后才能将产物标记为可用。

增加失败上传清理及孤立对象回收机制，回收前必须核对数据库引用与保留策略。

## 六、执行调度改造【P0，重点】

### 6.1 持久化任务队列

废弃生产模式下依赖单执行槽、进程内线程及内存状态管理的调度方式。

使用 PostgreSQL 实现持久化任务队列。

任务包含：

- job_id。
- job_type。
- run_id。
- trial_id。
- 状态。
- 优先级。
- 当前尝试次数。
- 最大尝试次数。
- next_run_at。
- worker_id。
- lease_expires_at。
- fencing_token。
- 错误信息。
- 创建和更新时间。

Worker 通过数据库事务及 SELECT FOR UPDATE SKIP LOCKED 领取任务。

领取任务后立即提交事务，不允许持有数据库行锁等待外部 Agent 或 LLM 返回。

### 6.2 执行与评测分离

建立两个独立 Worker：

Execution Worker：

- 领取 Agent 执行任务。
- 调用 Agent Adapter。
- 采集执行结果与 Trace。
- 保存 ExecutionRecord。
- 固定证据快照。
- 创建后续评测任务。

Evaluation Worker：

- 领取评测任务。
- 加载固定执行记录和评测标准。
- 执行确定性断言与 LLM Grader。
- 持久化评测结果。
- 更新实验进度。

两类 Worker 分别配置并发限制、调用超时及重试策略。

不得因为 LLM Judge 耗时过长阻塞全部 Agent 执行任务。

### 6.3 调度粒度

采用 Run → Task → Trial 的业务层级。

- Run：一次完整实验。
- Task：某一道 Case 对应的评测任务。
- Trial：该 Case 的一次独立执行。

调度粒度以 Trial 为主。

一个 Run 可以包含多个并发 Trial。

同一 Trial 内存在依赖关系的多轮对话仍按顺序执行。

不同 Trial 使用独立会话和必要的环境隔离。

### 6.4 并发限制

支持以下粒度的并发控制：

- 平台全局并发。
- Execution Worker 并发。
- Evaluation Worker 并发。
- 单个 Agent 并发。
- 单个 Run 并发。
- 单个项目并发及资源配额。

并发限制必须跨 Worker 生效，不得仅依赖单进程 Semaphore。

支持排队等待，不再因为已有实验执行而直接拒绝所有后续实验。

### 6.5 任务状态机

统一基础任务状态：

- queued：等待执行。
- running：正在执行。
- retry_wait：等待重试。
- succeeded：执行成功。
- failed：执行失败。
- cancelled：任务取消。
- recovery_required：执行结果不确定，需要恢复检查。

业务层分别记录 Agent 执行状态和评测结果。

必须区分：

- Agent 业务任务失败。
- Evaluator 判断不通过。
- 平台基础设施异常。
- 证据不足导致 unknown。

Evaluator 判定 fail 不代表 Worker 执行失败。

### 6.6 幂等机制

以下操作必须支持幂等：

- 创建 Run。
- 创建 Trial 任务。
- 提交执行结果。
- 创建评测任务。
- 保存评测结果。
- SDK Trace 上报。
- 在线巡检调度。

对于外部 API，继续支持现有 Idempotency-Key。

幂等记录需要包含请求摘要及操作结果，相同 Key 对应不同请求时返回冲突。

使用数据库唯一约束避免重复生成任务或重复写入结果。

执行结果持久化和评测任务创建必须在同一数据库事务中完成，避免执行完成但评测任务丢失。

### 6.7 故障恢复

采用任务租约、Worker 心跳和超时回收机制。

要求：

1. Worker 领取任务时获得租约和执行标识。
2. 执行过程中定期更新心跳。
3. Worker 异常退出后，由恢复调度器检查过期任务。
4. 已持久化成功的 Trial 不得重复执行。
5. 已保存 ExecutionRecord 但尚未评分的任务，仅恢复评测环节。
6. 旧 Worker 的租约失效后，不得覆盖新 Worker 已提交的结果。
7. 已提交给异步 Agent 的任务，优先根据已保存的 external_task_id 查询原任务状态。
8. 对结果不确定且可能产生副作用的 Agent 调用，不得盲目重新提交，应进入 recovery_required。
9. 超过最大重试次数后进入失败状态，保存原因并允许人工处理。

系统采用至少一次任务领取与幂等结果提交机制，不承诺跨外部 Agent 的全链路 exactly-once。

### 6.8 取消与重试

支持 Run 和 Trial 取消。

取消时：

- 尚未领取的任务直接取消。
- 正在执行的任务停止后续调度，并支持协作式取消。
- 外部 Agent 不支持取消时，明确显示状态及限制。
- 已保存的历史记录不得删除。

支持单个失败 Trial 重新执行。

人工复跑创建新的执行记录，不覆盖原始记录。

### 6.9 在线任务调度

复用持久化任务队列支撑：

- 在线样本评测。
- 定时巡检。
- 指标异常检测。
- 历史执行记录重评分。

在线评测和离线实验使用独立队列类型及资源配额。

巡检任务使用计划 ID 和调度时间组合去重，避免重复触发。

保留现有在线监控中心业务逻辑。

## 七、前端基础设施改造【P0】

### 7.1 统一 API 请求层

将分散的前端请求逻辑收敛至统一 API Client。

统一处理：

- 请求参数。
- 鉴权。
- 错误提示。
- 加载状态。
- 请求超时。
- 幂等请求标识。
- 分页。
- SSE 连接管理。

继续使用现有前端技术栈。

本次不引入 React 或 Vue，不重新设计已经确认的前端页面。

### 7.2 实验进度 SSE

新增或完善以下接口：

GET /api/v1/runs/{run_id}/events

支持事件：

- run.started
- trial.started
- trial.completed
- trial.failed
- evaluation.started
- evaluation.completed
- progress.updated
- run.completed
- run.failed
- run.cancelled

事件应包含 event_id、run_id、trial_id、事件类型和必要数据。

关键状态事件必须持久化。

支持：

- Last-Event-ID 断线恢复。
- 心跳保活。
- 连接异常自动重连。
- 历史事件补发。
- 事件过期时重新获取完整实验状态。
- 实验结束后关闭连接。
- SSE 不可用时降级为轮询。

前端进度必须来自后端真实任务状态，不得模拟进度。

### 7.3 统一实验进度展示

展示：

- 总 Trial 数。
- 排队数量。
- Agent 执行中数量。
- 评测中数量。
- 已完成数量。
- 失败数量。
- 当前执行耗时。

支持从异常 Trial 直接跳转至执行记录、Trace 和评测证据。

### 7.4 指标解释与证据下钻

复用现有 Explainability 模块。

建立统一跳转关系：

实验报告 → Case → Trial → Rubric 检查项 → Trace / Span → 原始证据或产物。

避免在不同中心重复实现相同业务详情组件。

保持页面简洁，删除不必要的描述性小字及重复说明。

## 八、安全与权限管理【P0】

### 8.1 基础鉴权

提供最小可用的用户身份认证与项目级权限隔离。

角色：

- 管理员：系统配置、用户及权限管理。
- 项目成员：管理 Case、Agent、发起评测。
- 只读成员：查看已授权的实验、报告与 Trace。

所有业务资源必须校验项目归属。

列表、详情、修改、导出、SSE 订阅及文件下载均执行权限检查。

本阶段不开发复杂组织架构、企业 SSO 和细粒度权限配置后台。

### 8.2 凭据管理

Agent API Key、LLM API Key、Collector Token 等敏感信息不得以明文写入业务数据库、日志或报告。

优先使用环境变量或专用凭据引用。

如果支持用户在平台内配置凭据，则使用成熟加密库实现加密存储，主密钥与数据库分离。

接口只返回凭据是否存在及脱敏状态。

Collector 上报凭据与普通用户凭据隔离，并限制其可写入的 Agent 及项目范围。

支持凭据撤销与轮换。

### 8.3 敏感数据保护

建立统一的敏感字段脱敏机制。

重点处理：

- Authorization。
- Cookie。
- API Key。
- Token。
- 密码。
- 个人隐私数据。

覆盖 Trace、ExecutionRecord、异常日志、导出报告及模型评测输入。

敏感数据不得默认发送给第三方 LLM Judge。

### 8.4 外部 Agent 接入安全

对外部 Agent 请求实行明确的目标访问策略、身份校验、超时限制、请求体大小限制和响应体大小限制。

保留受信任的本地 Mock Agent 测试能力，但本地开发模式与正式部署模式必须隔离。

环境配置和沙箱仍归属执行中心管理，不在基础设施页面重复设计。

禁止直接执行来自用户输入的任意命令或未授权代码。

## 九、安全与运维基础设施【P1】

### 9.1 资源配额

支持配置：

- 单项目最大并发任务数。
- 单次实验最大 Trial 数。
- Agent 请求超时。
- 单次评测最大输入大小。
- Trace 最大 Span 数。
- 单个产物最大文件大小。
- 在线抽样和巡检频率。
- LLM Judge 调用及成本预算上限。

达到上限时暂停、拒绝或标记任务，并提供明确错误信息，不得无限制重试。

### 9.2 结构化日志

采用统一结构化日志。

日志字段包括：

- request_id。
- run_id。
- trial_id。
- trace_id。
- job_id。
- worker_id。
- module。
- duration_ms。
- error_code。

实现 API 请求、任务执行、评测及异常的关联查询。

避免每个模块各自定义日志格式。

### 9.3 平台可观测性

记录以下基础设施指标：

- API 请求量、错误率、P95 耗时。
- 队列积压数量。
- 任务等待时长。
- Worker 在线状态。
- Worker 并发利用率。
- 任务重试率。
- 数据库连接池使用情况。
- 对象存储失败次数。
- Agent 调用异常率。
- Evaluator 调用异常率。

提供统一指标接口，为后续接入 Prometheus 等监控工具预留能力。

区分平台基础设施监控与外部 Agent 业务监控，不重复建设在线监控中心。

### 9.4 健康检查

提供：

- GET /health/live
- GET /health/ready

分别检查进程存活和服务就绪状态。

就绪检查覆盖数据库、对象存储及必要配置。

Worker 心跳及任务积压通过独立指标或状态接口提供。

外部 Agent 或 LLM 临时不可用不得直接导致整个 API 服务失去存活状态。

### 9.5 数据生命周期管理

支持可配置的数据保留期限。

分别管理：

- 普通 Trace。
- 在线运行记录。
- 历史实验。
- 失败任务。
- 日志。
- 临时上传产物。

已发布的 Case、Evaluator 版本及被历史报告引用的证据快照不得被自动清理破坏。

自动清理必须支持预览、引用检查及审计记录。

### 9.6 备份与恢复

提供数据库备份、恢复和对象存储数据保护说明。

至少使用隔离测试环境完成一次实际恢复验证。

不得仅提交备份脚本而不验证可恢复性。

## 十、部署改造【P0】

采用 Docker Compose 统一管理：

- api
- execution-worker
- evaluation-worker
- scheduler
- postgres
- minio

API、Worker 和 Scheduler 可复用同一个后端镜像，通过启动命令区分职责。

要求：

- 数据库和对象存储使用持久化卷。
- 数据库迁移具有独立且明确的执行步骤。
- 容器配置健康检查。
- 内部基础设施默认不向公网暴露。
- 支持优雅关闭与 Worker 任务交接。
- 支持按需增加 Worker 实例。
- 前端继续与 API 同源部署，保留现有页面。

提供开发环境与正式部署环境的配置示例。

保证通过 docker compose up --build 即可按照 README 完成新环境启动。

## 十一、完整开发顺序

1. 审计现有基础设施及接口兼容性。
2. 完成配置管理、异常处理和 FastAPI 迁移。
3. 完成 PostgreSQL 数据模型及 Repository。
4. 完成历史数据迁移工具。
5. 完成对象存储。
6. 完成持久化任务队列。
7. 拆分 Execution Worker 与 Evaluation Worker。
8. 完成幂等、并发限制、取消及故障恢复。
9. 完成 SSE 与前端 API 层改造。
10. 完成鉴权及敏感数据保护。
11. 完成 Docker Compose 部署。
12. 完成资源配额、日志、监控及生命周期管理。
13. 执行完整回归测试。

## 十二、验收标准

### 12.1 功能验收

- 可以从前端注册 Agent、选择已发布评测集并直接发起评测。
- 支持同步 HTTP、异步 HTTP、Fixture 与执行记录导入。
- 支持多个实验同时排队及执行。
- Agent 执行与 Evaluator 评分能够独立调度。
- 实验进度通过 SSE 实时更新。
- Trace、检查项、证据和报告可以正常下钻。
- 支持独立重评分，无须重新调用 Agent。
- 在线评测、巡检及异常回流 Case 中心功能正常。
- 服务重启后历史业务数据不丢失。

### 12.2 可靠性验收

必须通过自动化测试验证：

- 多 Worker 并发领取任务，不产生重复有效执行。
- 重复提交请求不会重复创建实验。
- Worker 领取任务后异常退出，可以安全恢复。
- 已完成的 Trial 不会因平台重启而全部重跑。
- ExecutionRecord 写入后发生故障，评测任务仍可恢复。
- 旧 Worker 失去租约后无法覆盖新结果。
- 外部异步任务可以根据已保存的任务 ID 恢复查询。
- 不确定的有副作用任务不会被自动盲目重跑。
- SSE 断线重连不导致进度倒退或重复累计。
- 单条评测失败不影响其他 Trial。
- 并发及资源配额跨 Worker 生效。
- 未授权用户无法读取其他项目的资源。
- 历史版本冻结及报告引用保持正确。

故障恢复测试必须包含真实进程终止与重新启动，不得仅模拟异常分支。

### 12.3 性能验收

使用本地无副作用 Mock Agent 进行压测。

至少测试：

- 10 个并发 Trial。
- 50 个并发 Trial。
- 100 个待调度 Trial。
- 大批量 Trace 分页查询。
- 多 Worker 并发运行。
- Agent 执行与在线评测混合运行。

记录吞吐量、排队时间、P95 延迟、数据库资源消耗及失败情况。

不得将本地 Mock Agent 性能直接宣称为真实生产环境容量。

## 十三、交付物

完成实际代码修改，并同步更新：

- README.md
- docs/backend-architecture.md
- docs/api-contract.md
- docs/data-model.md
- docs/infrastructure-spec.md
- docs/infrastructure-verification.md
- Docker Compose 配置。
- .env.example。
- 数据库迁移脚本。
- 历史数据迁移工具。
- 自动化测试与性能测试脚本。

架构文档须包含：

- 整体部署架构图。
- Run → Trial → Worker 调度流程图。
- 执行与评测分离流程图。
- 故障恢复流程图。
- 数据库与对象存储职责图。

最终汇报必须区分：

1. 已实现并通过验证的功能。
2. 已实现但尚未充分验证的功能。
3. 未实现及明确延期的功能。
4. 自动化测试结果。
5. 实际故障恢复验证结果。
6. 性能测试结果。
7. 已知问题及后续建议。

先完成 P0 核心基础设施闭环，再进行 P1 完善。不得因基础设施改造扩大其他业务模块的开发范围。

## 目标架构图

独立任务领取、恢复和对象存储为待实施设计。

### 整体部署

```mermaid
flowchart LR
    Client[同源工作台及 SDK] --> API[API 容器]
    API --> PG[(PostgreSQL)]
    Scheduler[Scheduler] --> PG
    Execution[Execution Worker] --> PG
    Evaluation[Evaluation Worker] --> PG
    API --> S3[(私有对象存储)]
    Execution --> S3
    Evaluation --> S3
```

### Run 到 Worker

```mermaid
flowchart LR
    Run[冻结 Run] --> Task[每道 Case 一个 Task]
    Task --> Trial[按重复次数生成 Trial]
    Trial --> Jobs[持久化 Job]
    Jobs -->|租约领取| Worker[Worker]
    Worker --> Status[按 Trial 更新 Run 进度和事件]
```

### 执行与评测分离

```mermaid
sequenceDiagram
    participant E as Execution Worker
    participant A as 外部 Agent
    participant D as PostgreSQL
    participant V as Evaluation Worker
    E->>D: 领取执行任务并提交
    E->>A: 调用 Agent
    E->>D: 同一事务提交执行记录、快照和评分任务
    V->>D: 领取评分任务并提交
    V->>V: 使用已冻结标准和证据评分
    V->>D: 提交结果及 Run 进度
```

### 租约过期恢复

```mermaid
flowchart TD
    E[任务租约过期] --> R{执行记录已保存}
    R -->|是| V[补齐评测任务]
    R -->|否| A{存在外部任务 ID}
    A -->|是| Q[查询原任务并收集结果]
    A -->|否| S{确定可安全重试}
    S -->|是| T[按退避和重试上限重新排队]
    S -->|否| H[进入 recovery_required]
    Q --> F[提交时校验 fencing token]
    V --> F
```

### 数据职责

```mermaid
flowchart LR
    D[(PostgreSQL)] --> R[版本、Run、Job、事件、评分]
    D --> I[产物索引、归属、SHA-256 与保留状态]
    I -->|对象 Key| S[(私有 S3 兼容服务)]
    S --> F[大体积证据、快照和导出报告]
    User[已授权下载者] --> API[归属校验]
    API --> S
```
