# 项目 B 第一阶段后端架构

项目 B 在现有本地 HTTP 服务、文件持久化和单执行槽上完成内部评测。运行器接受 Fixture 或已有记录，固定测试集、用例和评分配置，保存每条执行记录，再进行独立评测。工作台启动时读取本地数据目录，空目录显示空状态。

## 模块职责

| 模块 | 职责 |
| --- | --- |
| project_b/catalog.py、project_b/data.py | 测试集及 Case 版本、输入和评分标准验证、冻结 |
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
    API --> Runner[单执行槽运行器]
    Catalog --> Runner
    Fixture[Fixture 数据] --> Record[统一 ExecutionRecord]
    Import[导入执行记录] --> Record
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
- 接单时验证完整执行数据，并以一次目录重命名发布初始状态、Suite 快照、规范化记录和原始输入。单执行槽内按 Suite 顺序及 repeat_index 处理。每次执行先落盘用例结果，再更新进度。
- 执行记录中的执行失败和单题评测异常都随结果保存，后续用例继续处理。服务重启将遗留运行标记为 failed / INTERRUPTED，保留已存在的用例结果与幂等回执。
- 重评分读取当时的 Suite 快照和已保存记录，可局部覆盖 expected、checks 或 rubric。新运行保存自己的评分配置、scoring_revision 和来源运行关系。
- 历史比较分别提供执行来源、评分条件及差异。评分器或规则发生变化时仍展示交集变化，并标记为不可直接比较。通过旧入口显式使用 rule_version_id 的运行仍可使用候选规则验证。

## 持久化与运行环境

- suites/ 兼容上一版测试集文件。suite-catalog/ 保存各测试集的版本集合及删除后的空集合。cases/ 保存独立 Case 版本。
- runs/<run_id>/ 包含 request.json、suite.json、source-records.json、records.json、status.json、cases/、report.json 和 report.html。
- 报告从磁盘读取，支持历史格式。评测资料写入用户指定本地目录，密码和令牌从本地环境配置读取，裁判快照只保存模型、评分器版本、估算费率和配置指纹。
- 进程持有独占目录写锁。写入使用同目录临时文件和原子替换。ACL、文件系统权限与备份由本机提供。

第一阶段使用当前 Python 标准库、原生前端和本地 JSON 文件。待独立设计和验证的后续范围包括 HTTP Agent Adapter、SDK、Trace Collector、Agent Registry、OpenTelemetry、分布式调度和自动优化外部 Agent。真实 Judge 供应商调用需另行验收。本阶段自动化验收使用本地替身。

[API 契约](api-contract.md) · [核心数据结构](data-model.md)
