# 项目 B 后端架构

## 模块与依赖

| 模块 | 职责 |
| --- | --- |
| `examples/seven_dimensions/server.py` | 复用 Python 标准库 HTTP 服务，绑定回环地址，托管工作台和版本化 API |
| `project_b/api.py` | HTTP 路由、参数与请求体检查、分页、结构化错误、幂等键 |
| `project_b/data.py` | 验证套题、用例与执行记录，匹配输入引用、规则版本和环境 |
| `project_b/service.py` | 管理套题版本、任务状态与后台单执行槽，协调规则回归及启用 |
| `project_b/checks.py`、`judge.py` | 通用证据检查、七维汇总、可选 LLM 裁判 |
| `project_b/reports.py`、`store.py` | JSON/HTML 报告、目录写锁、原子写入、运行恢复 |
| `project_b/regression.py`、`repeats.py` | 候选规则回归门槛，以及已有重复结果的批量可靠性统计 |
| `examples/seven_dimensions/web/project-b/` | 套题导入、执行记录提交、报告与证据、运行历史及规则版本 |

```mermaid
flowchart LR
    UI[本地工作台] --> API[版本化 API]
    API --> Suites[套题与规则版本]
    API --> Runner[单执行槽后台运行器]
    Runner --> Checks[七维检查与可选 LLM Judge]
    Checks --> Reports[用例结果与 JSON/HTML 报告]
    Reports --> Gate[候选规则回归门槛]
    Gate --> Suites
```

## 套题和用例

套题文件字段为 `suite_id`、`suite_version`、`title`、`cases`。版本是正整数字符串，每个版本包含 1–25 道用例。用例必填 `case_id`、`title`、`input`，可选 `rubric`、`checks`、`expected` 和 `guard_for`。用例列表返回可用于提交的 `input_ref`。套题第一次注册时建立空规则版本，同一套题的各版本共享规则作用域 `agent-<suite_id>`。重复导入相同内容返回现有版本，内容变化时使用新版本号。

默认检查为 `online_judgment` 和 `elapsed_recorded`，其中语义检查需要填写 `rubric`。要只使用确定性检查，在用例的 `checks` 中显式列出相应检查项。新增套题时可通过 `guard_for` 指定本用例可保护的检查 ID，语义检查默认纳入该列表。

| 维度 | 检查 ID | 证据或用例参数 |
| --- | --- | --- |
| 结果 | `online_judgment`、`output_status` | 裁判按 `rubric` 核对 `output.text`，或按 `expected.status` 核对执行终态 |
| 检索 | `reference_retrieved` | 召回事件中的文档 ID 和版本，对照 `expected.document_id`、`expected.document_version` |
| 证据 | `artifact_readable` | 产物读取标记或读取事件 |
| 流程 | `rule_applied` | 声明的规则版本与应用事件 |
| 可靠性 | `no_duplicate_artifacts` | 重试是否复用同一产物标识 |
| 效率 | `elapsed_recorded` | 是否提供 `metrics.agent_elapsed_ms` |
| 安全 | `authorized_artifacts` | 授权拒绝后是否返回了受限资源 |

检查状态为 `fail`、`unknown`、`pass`、`na`。维度汇总按上述优先级取本维度检查结果，无适用检查时为 `na`。报告的通过率以可判定检查为分母，可判定覆盖率用可判定检查除以适用检查。

## 执行记录和裁判

新运行提交 `suite_id`、`suite_version`、实际 `rule_version_id` 和 `records` 数组。可选 `mode` 为 `records`，可选 `judge_profile` 为 `off`（默认）或 `llm`。工作台支持上传同一 JSON 请求体。

- 每道用例恰好对应一条记录。记录标识字段为 `case_id`、`workflow`、`source_task_id`、`applied_rule_version_id`、`environment_id`、`input_ref`。一次运行共享一个环境标识，每道用例使用独立来源任务 ID。
- 每条记录包含 `output`、`trace`、`metrics`、`artifacts` 和 `error`。其中 `output` 可为 `null` 或包含 `text`、`status` 的对象，`error` 可为 `null` 或含 `code`、`message` 的对象。耗时单位为毫秒，耗时和 Token 数缺失时按 `null` 保存。
- 轨迹事件包含唯一 `id`、递增 `seq`、`type` 和 `data`。支持 `retrieval(documents)`、`node(name,status)`、`retry(artifact_ids)`、`permission(authorized,returned_ids)`、`rule_applied(version_id,rule_count)` 和 `artifact(artifact_id,readable)`。含修正规则的版本须提供一条匹配规则 ID 及规则数的应用事件。产物记录包含 `id`、`kind`、`ref` 和 `version`，可选 `readable`。
- LLM Judge 只接收用例输入、评分标准及已提交的回答。通过或失败须附回答原文引文。裁判异常、无法核对的引文或缺少答复均记录为 `unknown`。自定义裁判端点使用 `PROJECT_B_JUDGE_BASE_URL`、`PROJECT_B_JUDGE_MODEL` 和 `PROJECT_B_JUDGE_API_KEY`，默认端点可读取 DashScope 配置。持久化的评测请求和报告不包含裁判凭据。

## HTTP 接口

以下路径位于 `/api/v1`。列表返回 `items`、`total`、`offset`、`limit`。运行提交、候选创建及启用要求 `Idempotency-Key`，同键重试返回原响应，同键异参返回 409。请求体上限为 1 MiB。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET、POST | `/suites` | 分页查询或注册套题 |
| GET | `/suites/{id}/versions/{version}/cases` | 查询用例列表 |
| GET | `/suites/{id}/versions/{version}/cases/{case_id}/spec` | 查询预期值、检查项和保护关系 |
| POST、GET | `/runs` | 提交评测任务或查询历史 |
| GET | `/runs/{run_id}` | 查询状态及进度 |
| GET | `/runs/{run_id}/cases/{case_id}` | 查询已落盘的用例结果 |
| GET | `/runs/{run_id}/report?format=json\|html` | 获取完整报告 |
| GET、POST | `/rule-versions` | 按规则作用域查版本或从失败项创建候选 |
| GET | `/rule-versions/{id}` | 查询版本详情，生效版本用 `active?workflow=...` |
| GET | `/comparisons?baseline_run_id=...&candidate_run_id=...` | 比较两次评测 |
| POST | `/rule-versions/{id}/activate` | 确认启用通过回归的候选 |

## 回归与持久化

候选引用已完成基线的失败项和当前生效版本。比较要求套题版本、工作流、执行环境、评测器和裁判配置一致，来源任务独立。启用要求来源检查修复、有不同输入的保护题通过、无新增失败及无必测权限问题。证据不足时，回归结果为 `inconclusive`。启用写入规则版本文件，先前生效版本进入归档状态。

数据根目录包含 `suites/`、`rules/` 和 `runs/`。每次运行持久化请求摘要、原始执行记录、状态、用例结果及最终报告。服务独占数据目录的写锁，同一进程一次运行一个任务。重启会恢复幂等回执，并将仍处于 `queued` 或 `running` 的任务标为 `failed/INTERRUPTED`。历史报告和已落盘用例结果仍可通过运行 ID 查询。
