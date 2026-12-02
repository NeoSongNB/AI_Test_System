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

运行和重评分返回 HTTP 202 及 run_id、status_url。状态为 queued、running、completed 或 failed。为兼容已有客户端，total_cases 与 finished_cases 统计执行次数。报告中的 summary.total_cases 统计不同 Case，summary.total_attempts 统计执行次数。

scoring 是以 case_id 为键的对象，每项可替换 expected、checks、rubric 或 guard_for，也可填写可选 explainability 描述。未显式填写描述时仅继承有效评分规则未变化的检查描述。重评分新建独立运行，原始执行记录和原评测结果均可按原 Run ID 查询。标准执行比较与共享记录的评分比较分别使用 scope=execution 和 scope=scoring。新解释接口及新报告可选字段不替换原接口契约。元数据验证错误沿用 422 INVALID_REQUEST，可通过 error.details.violations 获取 Case 及字段路径。

## 兼容规则接口

已使用 rule_version_id 的客户端可继续查询 /rule-versions 与 /rule-versions/{id}。生效版本使用 /rule-versions/active?workflow=...。POST /rule-versions 从失败基线创建候选，POST /rule-versions/{id}/activate 确认启用。候选流程适用一次执行的 records 模式。普通 Fixture、导入和重评分可省略 rule_version_id。

## 错误

响应体为 error 对象，字段包括 code、message 和 details。

| HTTP | 含义与示例 |
| --- | --- |
| 400 | INVALID_JSON、INVALID_LENGTH |
| 403 | LOCAL_ONLY，Host 或 Origin 无效 |
| 404 | NOT_FOUND，资源或路由不存在 |
| 409 | RUN_BUSY、SUITE_FROZEN、CASE_FROZEN、SUITE_VERSION_EXISTS、CASE_VERSION_EXISTS、IDEMPOTENCY_CONFLICT、CASE_NOT_READY、RUN_NOT_COMPLETED |
| 413 / 415 | BODY_TOO_LARGE 或 UNSUPPORTED_MEDIA_TYPE |
| 422 | INVALID_REQUEST，字段、规则、路径、版本、输入关联或幂等键无效 |
| 503 | JUDGE_NOT_CONFIGURED 或 SERVER_STOPPING |
| 500 | INTERNAL_ERROR，返回供定位的 error_id |

[核心数据结构](data-model.md)
