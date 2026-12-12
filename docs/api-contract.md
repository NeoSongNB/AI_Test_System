# 项目 B API 契约

## 约定

服务默认在 127.0.0.1:8765 监听。下表所有路径带 /api/v1 前缀。请求体使用 UTF-8 application/json，最大 1 MiB。列表返回 items、total、offset、limit，默认 limit 为 20，最大为 100。ID 和版本均为字符串。

注册 Agent、创建 Agent 配置版本、提交运行、重评分以及旧规则创建与启用需要 Idempotency-Key，长度 1–128，允许字母、数字、下划线、短横线、点和冒号。同一键及请求重试返回原回执。同键不同请求返回 409。测试集与 Case 的 POST 在同版本同内容时返回 200。

## 测试集与 Case

| 方法 | 路径 | 参数与结果 |
| --- | --- | --- |
| POST | /suites | suite_id、name 或 title、可选 version 或 suite_version、description、domain。使用 case_ids 引用用例库，或使用 cases 内嵌定义。新建返回 201 |
| POST | /suites/validate | 使用与 POST /suites 相同的定义，只读校验并返回规范化 Case 解释预览和 warnings，不保存、执行或调用模型 |
| GET | /suites/{id}/versions/{version}/preview | 评测员读取精确版本的 Case 解释预览、已声明维度及完整性提示 |
| GET | /suites | 分页列出各 Suite 版本，支持 workflow 过滤 |
| GET | /suites/{id} | 返回最新版本或 query version 指定的版本，以及所有版本和运行引用数 |
| PUT | /suites/{id} | 更新请求体 version 指定的未引用版本，默认最新。接受名称、描述、领域和 Case 定义的局部更新 |
| DELETE | /suites/{id} | query version 指定待删除版本，省略时删除该测试集所有版本。被引用版本受保护 |
| POST | /suites/{id}/versions | 从 base_version 指定的版本派生，默认最新。可提交版号或由服务递增，可替换 case_ids 或 cases |
| GET | /suites/{id}/cases | Case 列表，支持 query version、offset、limit。列表只返回输入及管理字段 |
| GET | /suites/{id}/versions/{version}/cases | 兼容列表接口，返回 case_id、title、input、input_ref |
| GET | /suites/{id}/versions/{version}/cases/{case_id}/spec | 评测员读取指定快照的预期、检查和输入定义 |
| POST | /cases | 创建用例或新版本，以请求体 case_id 和 case_version 标识 |
| GET | /cases | 分页返回独立 Case 库的最新版本及冻结状态 |
| GET | /cases/{id} | 返回 definition、versions、frozen、created_at、updated_at，支持 query version |
| PUT | /cases/{id} | 更新未冻结 Case。请求体 case_version 可指定版本，默认最新 |

## Agent Registry

| 方法 | 路径 | 参数与结果 |
| --- | --- | --- |
| POST | /agents | 注册 Agent 并保存配置版本 1，返回 201 和 Agent 摘要 |
| GET | /agents | 分页返回各 Agent 的摘要及最新版本 |
| GET | /agents/{id} | 返回 Agent 摘要、版本列表和创建时间 |
| GET | /agents/{id}/versions/{version} | 返回指定版本的配置，包括可供编辑的 secret_ref 环境变量名 |
| POST | /agents/{id}/versions | 提交完整配置并创建下一版，返回 201。可省略 config_version |

Agent ID 在注册后固定。鉴权值由本机环境读取。 [Agent 配置字段与示例](agent-integration-guide.md)

## 运行与历史

| 方法 | 路径 | 参数与结果 |
| --- | --- | --- |
| POST | /runs | 必填 suite_id 和 suite_version。records（默认）接收 records 数组，fixture 接收 fixtures 数组，可携带 rule_version_id。external_http 接收 agent_id 和 agent_config_version。三种模式均可选 repeat_count、judge_profile、judge_model |
| GET | /runs | 分页，支持 suite_id、suite_version、workflow、mode、status |
| GET | /runs/{id} | 状态、当前 Case 与 repeat 索引、进度、评分器及 Suite 版本。HTTP 运行额外返回 agent 快照、total_suite_cases 与 current_external_task_id |
| GET | /runs/{id}/events | SSE 进度流，支持 `Last-Event-ID` 和首次订阅使用的 `after` 查询参数 |
| POST | /runs/{id}/cancel | 空 JSON 对象 `{}`。取消尚未领取的 Run 并返回状态，重复请求返回同一取消状态。其他状态返回 409 RUN_NOT_QUEUED |
| GET | /runs/{id}/cases/{case_id} | 单次结果。多次执行时返回已完成的 attempts。可用 query repeat_index 查看指定执行 |
| GET | /runs/{id}/cases/{case_id}/explanation | 可选 repeat_index。返回 version、context_origin、有效 Case 上下文及各次检查解释（名称、目的、目标、实际观测状态与证据定位）；不重新评测。旧记录缺快照时按已存检查降级 |
| GET | /runs/{id}/records | 原始 source_records 和规范化后的 records。HTTP 运行两者均为已收集的规范化记录，另返回 external_tasks |
| GET | /runs/{id}/report | 完成后返回 JSON 报告，设置 format=html 返回自包含 HTML |
| POST | /runs/{id}/rescore | 为已完成运行创建新的评分运行。可选 judge_profile、judge_model、scoring |
| GET | /comparisons | 必填 baseline_run_id、candidate_run_id。输出 comparable、scope、gate、reasons 和 Case、检查、维度、指标及证据差异 |

外部运行的请求示例。

```json
{
  "mode": "external_http",
  "agent_id": "mock-shopping-sync",
  "agent_config_version": "1",
  "suite_id": "shopping-project10",
  "suite_version": "1",
  "repeat_count": 1,
  "judge_profile": "off"
}
```

外部 Agent 的 HTTP、映射和执行失败写入对应 Case 执行记录。接单错误使用下方通用错误格式。创建 Run 的 Idempotency-Key 保护平台接单。外部系统自身的写入幂等仍由其业务接口处理。

judge_profile 为 off（默认）或 llm。只在存在适用语义检查且观察到所需输出时调用配置的裁判。judge_model 仅在启用时可选，用于覆盖配置的模型名。评分配置在接单时固定。repeat_count 为 1–10，提交数据最大 768 KiB，单次任务最多 200 次执行。

默认模型及协议为火山方舟 doubao-seed-2-1-lite-260915 和 Responses API，模型密钥从 PROJECT_B_JUDGE_API_KEY 读取，官方方舟端点也可使用本机 ARK_API_KEY。使用 PROJECT_B_JUDGE_API、PROJECT_B_JUDGE_BASE_URL 和 PROJECT_B_JUDGE_MODEL 可显式配置其他兼容裁判端点。请求以非流式发送，关闭方舟响应存储，根据 Judge 检查发送文本和声明的图片证据。兼容协议值为 responses 和 chat_completions。

运行和重评分返回 HTTP 202 及 run_id、status_url。状态为 queued、running、completed、failed 或 cancelled。新运行允许排队，持久化队列最多等待 64 个 Run。队列已满时返回 409 RUN_BUSY，请求尚未接单，可使用原幂等键重试。取消未领取的 Run 会释放排队名额，保留原提交回执并发送 run.cancelled。仍在排队的新 Job 可在重启后继续调度。已领取且未结束的运行标记为 INTERRUPTED，由用户确认后另行发起。为兼容已有客户端，total_cases 与 finished_cases 统计执行次数。报告中的 summary.total_cases 统计不同 Case，summary.total_attempts 统计执行次数。

scoring 是以 case_id 为键的对象，每项可替换 expected、checks、rubric 或 guard_for，也可填写可选 explainability 描述。未显式填写描述时仅继承有效评分规则未变化的检查描述。重评分新建独立运行，原始执行记录和原评测结果均可按原 Run ID 查询。标准执行比较与共享记录的评分比较分别使用 scope=execution 和 scope=scoring。新解释接口及新报告可选字段不替换原接口契约。元数据验证错误沿用 422 INVALID_REQUEST，可通过 error.details.violations 获取 Case 及字段路径。

## 兼容规则接口

已使用 rule_version_id 的客户端可继续查询 /rule-versions 与 /rule-versions/{id}。生效版本使用 /rule-versions/active?workflow=...。POST /rule-versions 从失败基线创建候选，POST /rule-versions/{id}/activate 确认启用。候选流程适用一次执行的 records 模式。普通 Fixture、导入和重评分可省略 rule_version_id。

## 错误

响应体保留 `error.code`、`error.message` 和可选的 `error.details`，并返回顶层 `request_id`。每个经过应用处理的响应也通过 `X-Request-ID` 返回请求标识。Collector 保留 SDK v1 的错误码及精简错误详情。

| HTTP | 含义与示例 |
| --- | --- |
| 400 | INVALID_JSON、INVALID_LENGTH |
| 403 | LOCAL_ONLY，Host 或 Origin 无效 |
| 404 | NOT_FOUND，资源或路由不存在 |
| 409 | RUN_BUSY、SUITE_FROZEN、CASE_FROZEN、SUITE_VERSION_EXISTS、CASE_VERSION_EXISTS、IDEMPOTENCY_CONFLICT、CASE_NOT_READY、RUN_NOT_COMPLETED |
| 413 / 415 | BODY_TOO_LARGE 或 UNSUPPORTED_MEDIA_TYPE |
| 422 | INVALID_REQUEST，字段、规则、路径、版本、输入关联或幂等键无效 |
| 408 | REQUEST_TIMEOUT，读取请求体超时 |
| 503 | JUDGE_NOT_CONFIGURED、SERVER_STOPPING 或 DATABASE_UNAVAILABLE |
| 500 | INTERNAL_ERROR，可用 request_id 关联服务日志 |

## 实验进度与健康检查

进度流返回 `text/event-stream`，事件包含 `event_id`、`run_id`、`trial_id`、`type` 和 `data`。Trial 事件带 `case_id` 和 `repeat_index`。事件类型包括 `run.started`、`trial.started`、`trial.completed`、`trial.failed`、`evaluation.started`、`evaluation.completed`、`progress.updated`、`run.completed` 和 `run.failed`。

最近 128 个事件随 Run 状态原子持久化，事件编号在同一 Run 内递增。客户端可先读取 `GET /runs/{id}` 的 `event_cursor`，用 `after` 开始订阅。自动重连时 `Last-Event-ID` 优先。游标早于可用历史时，`progress.reset` 提供完整 Run 状态。连接每 15 秒保活，终止后关闭。切回轮询时读取完整状态。

进度计数包括总 Trial、排队、Agent 执行中、评测中、完成和失败。Rubric 评分为 fail 的 Trial 仍可正常完成评测。报告及单题证据继续使用原详情和 Trace 接口。

`GET /health/live` 和 `GET /health/ready` 位于 `/api/v1` 之外，沿用工作台回环校验。就绪接口核对工作台状态。配置 PostgreSQL 后，也检查数据库连接和 Alembic 版本。

[核心数据结构](data-model.md)


## Trace 中心

工作台路由继承现有回环与 Origin 校验。SDK 仅使用上报接口，另需绑定到注册 Agent 的 `X-API-Key`。请求、ACK、大小限制与可重试状态见 [SDK v1 上报协议](../sdk/python/docs/protocol-v1.md)。

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| POST | /traces | v1 收据，包含 accepted_spans、duplicate_spans、accepted_ends、duplicate_ends |
| GET | /traces | `items`、`total`、`offset`、`limit`，仅含 Trace 概要 |
| GET | /traces/summary | `trace_count`、`complete_count`、`complete_rate`、`anomaly_count`、`average_duration_ms`、`span_count` |
| GET | /traces/{agent_id}/{trace_id} | Trace 详情及采集异常 |
| GET | /traces/{agent_id}/{trace_id}/spans | Span 树关系、来源、状态和时间概要 |
| GET | /traces/{agent_id}/{trace_id}/spans/{span_id} | 完整 Span，可用 `span_source` 指定同 ID 的来源 |
| GET | /traces/{agent_id}/{trace_id}/raw | 分页的脱敏来源批次，单页最多 32 批 |
| GET | /traces/{agent_id}/{trace_id}/export | 可导入的 JSON，包含概要、Span 和脱敏来源证据 |
| POST | /traces/import/validate | 原子预览格式、归档目标、文件声明与重复状态 |
| POST | /traces/import | 再次校验后写入，全部重复时返回 200，新导入返回 201 |
| GET | /runs/{run_id}/trials/{trial_id}/traces | 按轮次查询 Trial 的轨迹，可包含用户显式关联的导入证据 |
| POST | /runs/{run_id}/trials/{trial_id}/traces/snapshot | 为已完成 Run 的 Trial 固定最新可评测证据，返回 `snapshot_id` |

列表与统计共同接受 `agent_id`、`agent_version`、`run_id`、`trial_id`、`case_id`、`trace_id`、`source`、`execution_status`、`collection_status`、`start`、`end`、`span_type` 和 `q`。日期用带时区的 ISO 8601，时间范围基于 Trace 创建时间。列表可附 `offset`、`limit` 和 `sort=time|duration`。详情、Span 及导出可通过 `snapshot_id` 指定历史证据。Agent、Trace 和 Span 均用协议标识，HTTP 路径中的单点与双点分别可用 `!dot` 和 `!dotdot`。

导入请求提供 `document`（JSON 值）或 `document_json`（原始 JSON 字符串），可另传归档 `agent_id`。支持 Trace v1 信封或批次、导出的 Trace JSON、单条旧 ExecutionRecord 和旧事件数组。格式错误可通过 `error.details.path` 定位信封或事件。可同时提供明确确认的 `run_id` 和 `trial_id`，归档 Agent 必须与原 Trial 一致。导入产生独立标识，文件声明只留作参考，原 Trial 的证据快照不会因此变化。

`POST /runs/{run_id}/rescore` 接受可选 `trace_snapshots`，其键为原记录的 Trial ID，值为该 Trial 的快照 ID。其余记录继续使用原快照。兼容没有任何 Trace 字段的历史报告。

## 在线评测与监控

路径统一带 /api/v1，继承 Workbench 回环和同源限制。状态写操作使用 Idempotency-Key，配置 PATCH 带当前 revision。人工导入按 Agent ID 与 record_id 去重，预览不会落盘。SDK 生产者继续走具有独立 Agent 凭据的 /traces。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | /monitoring/overview、/monitoring/dashboard、/monitoring/metrics | 分别读取关键指标、完整看板和时间序列。支持 start、end、grain 及 Agent、版本、任务类型、环境、模型、Skill、Tool。 |
| GET | /monitoring/agents、/monitoring/models、/monitoring/skills、/monitoring/tools | 对象指标及 Trace 或 Span 证据引用。 |
| GET / POST / PATCH | /monitoring/rules、/monitoring/rules/{id} | 列表、创建及修改阈值、比较符、范围、窗口、最小样本、连续触发和冷却。 |
| GET | /monitoring/alerts、/monitoring/alerts/{id} | 事件分页及详情，包含证据和操作历史。 |
| POST | /monitoring/alerts/{id}/acknowledge、/close、/case-candidate | 确认、关闭或将所选 agent_id 和 trace_id 提交为候选。 |
| POST | /online-executions/import/validate、/online-executions/import | 验证或保存真实 ExecutionRecord。提交 agent_id、agent_version、record_id、confirmed_real、record，可选 task_type、outcome_verified、reference 和 business_context。 |
| GET | /online-evaluations、/online-evaluations/summary、/online-evaluations/{id} | 评测列表、样本统计、冻结证据及 Rubric 结果。筛选包含时间、Agent、版本、环境、状态、任务类型、策略和来源。 |
| GET / POST / PATCH | /sampling-policies、/sampling-policies/{id} | 创建或修改策略。evaluator 引用已发布 suite_id、suite_version 和 case_id，服务器保存规则快照。 |
| POST | /online-evaluations/{id}/rescore、/review、/case-candidate、/cancel | 新建重评分、创建待复核任务、加入候选池或取消等待中的评分。重评分默认使用原策略版本，可传正整数 `policy_revision` 选择同一策略下相同 Agent、测试集及 Case 的其他版本。新评测引用原证据快照，并保留来源评测。 |
| GET / POST / PATCH | /patrol-plans、/patrol-plans/{id} | 配置本地授权测试环境、Agent 配置版本、已发布评测集、周期和通过率阈值。 |
| POST / GET | /patrol-plans/{id}/run、/patrol-plans/{id}/executions | 触发独立 Run 和查询历史状态、Run ID、报告 URL。 |

评测任务状态为 pending、running、completed、failed 或 cancelled。事件状态为 pending、acknowledged、recovered 或 closed。常见新增错误码包括 ONLINE_REVISION_CHANGED、ONLINE_WINDOW_TOO_LARGE、ONLINE_QUOTA、PATROL_BUSY。
