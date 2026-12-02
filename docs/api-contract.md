# 第一阶段 API 契约

## 约定

服务默认在 127.0.0.1:8765 监听。下表所有路径带 /api/v1 前缀。请求体使用 UTF-8 application/json，最大 1 MiB。列表返回 items、total、offset、limit，默认 limit 为 20，最大为 100。ID 和版本均为字符串。

提交运行、重评分以及旧规则创建与启用需要 Idempotency-Key，长度 1–128，允许字母、数字、下划线、短横线、点和冒号。同一键及请求重试返回原回执。同键不同请求返回 409。测试集与 Case 的 POST 在同版本同内容时返回 200。

## 测试集与 Case

| 方法 | 路径 | 参数与结果 |
| --- | --- | --- |
| POST | /suites | suite_id、name 或 title、可选 version 或 suite_version、description、domain。使用 case_ids 引用用例库，或使用 cases 内嵌定义。新建返回 201 |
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

## 运行与历史

| 方法 | 路径 | 参数与结果 |
| --- | --- | --- |
| POST | /runs | 必填 suite_id 和 suite_version。mode 为 records（默认）或 fixture，分别提交 records 或 fixtures 数组。可选 repeat_count、judge_profile、judge_model、兼容 rule_version_id |
| GET | /runs | 分页，支持 suite_id、suite_version、workflow、mode、status |
| GET | /runs/{id} | 状态、当前 Case 与 repeat 索引、进度、评分器及 Suite 版本 |
| GET | /runs/{id}/cases/{case_id} | 单次结果。多次执行时返回已完成的 attempts。可用 query repeat_index 查看指定执行 |
| GET | /runs/{id}/records | 原始 source_records 和规范化后的 records |
| GET | /runs/{id}/report | 完成后返回 JSON 报告，设置 format=html 返回自包含 HTML |
| POST | /runs/{id}/rescore | 为已完成运行创建新的评分运行。可选 judge_profile、judge_model、scoring |
| GET | /comparisons | 必填 baseline_run_id、candidate_run_id。输出 comparable、scope、gate、reasons 和 Case、检查、维度、指标及证据差异 |

judge_profile 为 off（默认）或 llm。只在存在适用语义检查且观察到所需输出时调用配置的裁判。judge_model 仅在启用时可选，用于覆盖配置的模型名。评分配置在接单时固定。repeat_count 为 1–10，提交数据最大 768 KiB，单次任务最多 200 次执行。

默认模型及协议为火山方舟 doubao-seed-2-1-lite-260915 和 Responses API，模型密钥从 PROJECT_B_JUDGE_API_KEY 读取，官方方舟端点也可使用本机 ARK_API_KEY。使用 PROJECT_B_JUDGE_API、PROJECT_B_JUDGE_BASE_URL 和 PROJECT_B_JUDGE_MODEL 可显式配置其他兼容裁判端点。请求以非流式发送，关闭方舟响应存储，根据 Judge 检查发送文本和声明的图片证据。兼容协议值为 responses 和 chat_completions。

运行和重评分返回 HTTP 202 及 run_id、status_url。状态为 queued、running、completed 或 failed。为兼容已有客户端，total_cases 与 finished_cases 统计执行次数。报告中的 summary.total_cases 统计不同 Case，summary.total_attempts 统计执行次数。

scoring 是以 case_id 为键的对象，每项可替换 expected、checks、rubric 或 guard_for。重评分新建独立运行，原始执行记录和原评测结果均可按原 Run ID 查询。标准执行比较与共享记录的评分比较分别使用 scope=execution 和 scope=scoring。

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
