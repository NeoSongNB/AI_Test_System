# 项目 B 后端架构

项目 B 在现有本地 HTTP 服务、文件持久化和单执行槽上完成内部评测。运行器接受 Fixture、已有记录或外部 Agent HTTP 运行计划。它固定测试集、用例和评分配置，保存每条执行记录，再进行独立评测。工作台启动时读取本地数据目录，空目录显示空状态。

## 模块职责

| 模块 | 职责 |
| --- | --- |
| project_b/catalog.py、project_b/data.py | 测试集及 Case 版本、输入和评分标准验证、冻结 |
| project_b/agent_registry.py | Agent 注册、不可变配置版本与环境变量凭据引用 |
| project_b/mapping.py、project_b/agent_http.py | 公开输入映射、目标校验、认证、连接及响应边界 |
| project_b/agent_adapters.py | 统一 prepare、submit、wait、collect，支持同步调用与异步任务查询 |
| project_b/runner.py | 逐 Case、逐 repeat、逐轮执行，维持会话并构建记录 |
| project_b/records.py | Fixture 展开、规范化记录、多轮序列、观测与指标校验 |
| project_b/service.py | 调度、进度、失败隔离及历史重评分 |
| project_b/assertions.py、project_b/checks.py | 嵌套 JSON 路径、声明式规则、四态及七维判定 |
| project_b/judge.py | 独立语义评分、校验来源与引用、单独记录资源开销 |
| project_b/reports.py | Case 和 Suite 统计、重复观测、JSON/HTML 报告 |
| project_b/regression.py | 历史比较、可比条件、评分差异及兼容候选验证 |
| project_b/store.py、project_b/api.py | 原子落盘、目录写锁、中断恢复及版本化 HTTP 接口 |
| examples/seven_dimensions/server.py、web/project-b/ | 本地工作台与前端资源托管 |

## 评测工作流

```mermaid
flowchart LR
    UI[工作台] --> API[版本化 API]
    API --> Catalog[Suite 与 Case 版本]
    API --> Registry[Agent Registry]
    API --> Runner[单执行槽运行器]
    Registry --> Runner
    Catalog --> Runner
    Fixture[Fixture 数据] --> Record[统一 ExecutionRecord]
    Import[导入执行记录] --> Record
    Runner --> Adapter[同步或异步 HTTP Adapter]
    Adapter --> External[外部 Agent]
    External --> Record
    Runner --> Record
    Record --> Rules[确定性断言]
    Record --> Judge[可选 LLM Judge]
    Rules --> Result[四态与七维汇总]
    Judge --> Result
    Result --> Report[持久化 JSON 与 HTML 报告]
    Report --> Compare[历史比较]
    Record --> Rescore[历史记录重评分]
    Rescore --> Runner
```

## 版本及调度

- Suite 版本保存 Case 快照。Case 纳入 Suite 快照后冻结该 Case 版本。Suite 版本被一次运行引用后冻结该 Suite 版本，包括被排队或中断的运行。
- Fixture 和导入模式接单时验证执行数据。HTTP 模式接单时固定 Agent 配置版本，验证执行次数与会话模式，生成逐题执行计划。三种模式通过同一个目录重命名发布初始状态和 Suite 快照，并共享执行槽。每次执行先落盘用例结果，再更新进度。
- Adapter 同步模式在 POST 返回后收集结果。异步模式在 POST 返回任务 ID 后立即持久化，再轮询状态，终态成功时收集结果。GET 网络故障可以有限重试。Case 提交 POST 只发一次，多轮中某轮失败结束该次执行，后续 Case 照常处理。
- Case 执行失败和单题评测异常都随结果保存。平台发生致命错误时 Run 标为 failed。服务重启会将遗留运行标为 failed / INTERRUPTED，保留已落盘的 Case、执行记录、外部任务 ID 和幂等回执。
- 重评分读取当时的 Suite 快照和已保存记录，可局部覆盖 expected、checks 或 rubric。新运行保存自己的评分配置、scoring_revision 和来源运行关系。
- 历史比较分别提供执行来源、评分条件及差异。评分器或规则发生变化时仍展示交集变化，并标记为不可直接比较。通过旧入口显式使用 rule_version_id 的运行仍可使用候选规则验证。

## 持久化与运行环境

- agents.json 保存 Agent 版本与写请求回执。对外返回的历史快照仅保留鉴权类型及请求头名称。
- suites/ 兼容上一版测试集文件。suite-catalog/ 保存各测试集的版本集合及删除后的空集合。cases/ 保存独立 Case 版本。
- runs/<run_id>/ 包含 request.json、suite.json、source-records.json、records.json、status.json、cases/、report.json 和 report.html。HTTP 运行额外在 executions/ 逐条保存规范化记录，异步任务 ID 存在 external-tasks.json。
- 报告从磁盘读取，支持历史格式。评测资料写入用户指定本地目录，密码和令牌从本地环境配置读取，裁判快照只保存模型、评分器版本、估算费率和配置指纹。
- 进程持有独占目录写锁。写入使用同目录临时文件和原子替换。ACL、文件系统权限与备份由本机提供。

工作台使用 Python 标准库、原生前端和本地 JSON 文件。第二阶段验收使用独立本地 HTTP Mock。 [第二阶段验收记录](phase2-verification.md)

[API 契约](api-contract.md) · [核心数据结构](data-model.md)
