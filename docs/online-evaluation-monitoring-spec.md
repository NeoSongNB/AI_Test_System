# 项目 B 在线评测与监控实施规格

日期 2026-12-07。需求方为项目 B。审查基线为 main 的 255e80c，以及正在开发的 Trace 中心和 Case 中心。

## 目标与范围

评测员从真实业务采集证据，查看运行性能及异常，使用冻结的声明式检查评价既有样本，将值得保留的样本交给 Case 中心审核。运维人员独立配置周期性巡检。P0 先贯通采集、指标、抽样、评分、Trace 和候选池。P1 增加阈值异常、复核、巡检、版本及资源限制。部署沿用本机工作台及现有 SQLite 和 JSON 持久化。

## 依赖审查

| 模块 | 现状及本次契约 |
| --- | --- |
| Agent 接入与 SDK | Agent Registry 区分配置版本。SDK v1 有界异步提交、默认关闭输入输出。由 Collector 验证 Agent 级写入权限。沿用 SDK v1 信封及结束记录。 |
| Trace Collector 和 Storage | 主线只有 Mock。正式 Collector 在 feature/trace-center 中开发，本模块从正式 Trace Store 读取已脱敏证据，不新增采集接口。案件跳转使用 Trace 中心的 URL。 |
| ExecutionRecord | 引用原始 Trace 和 Span，以现有断言根字段及观测标记转换证据。采集未知与实际 JSON null 分开。 |
| Evaluator | 当前可用引擎为 checks.evaluate，读取固定版本的 Case checks，返回四态。独立 Evaluator 发布中心尚未提供。以已发布的 Suite/Case 版本作为声明式评测器来源，任务保存冻结快照。LLM Judge 与人工结果录入依赖单独授权与管理能力。本迭代可持久化复核任务。 |
| Case 中心 | 并行版本提供 CaseCenter.add_candidate，接收 online 来源与证据并进入 pending。联动从服务端构建脱敏候选及溯源。 |
| 执行与报告 | 通过 Backend.start 创建独立 external_http Run，巡检使用稳定幂等键并保存其 Run ID。沿用历史状态及报告 API。 |
| 原型 | frontend-design 下最新原型有蓝色强调、简洁卡片、表格和在线入口。本次实现四个业务 Tab、筛选和基于真实数据的趋势图。 |

## 来源、关联与证据

正式 Trace Store 已授权的 SDK 上报必须同时无 Run/Trial 且显式 metadata.traffic_source=online，才进入在线指标。fixture、offline、patrol 及未知来源不进入指标。导入还需操作员确认来源；已有的 ExecutionRecord 补充证据走同样的采集可信边界。无业务任务 ID 的 Trace 各自保留；只有信封中的业务 task_id 相同且 Agent、版本、环境一致时归为一组。监控分别返回任务分组数量与调用状态。只有可验证的业务 Outcome 才可判断任务完成。模糊的输出、HTTP 成功和子 Span 成功均不能作为业务完成的证据。

Trace 流量和状态计数以 Trace 为单位。模型、Skill 和 Tool 以各自 Span 计数。Agent 层 Token 与成本优先使用明确上报的总消耗，否则求和互不包含的模型调用。单位不一致无法汇总时显示未知。所有均值、分位数、比例及用量返回有效样本数与观测覆盖率；全量采集覆盖率在缺业务计数时为未知。结束时间和启动时间保持 Collector 原来的含义。

自动抽样等待正在上报的 Trace 结束。SDK 连续 5 分钟未更新时，允许按部分证据抽样；未观测字段返回 unknown。新的完整证据可生成独立评分记录。在线以关联的唯一根 Agent Span 提取输入、输出、指标及可用引用。需要人工导入或业务数据方提供可信 Outcome、参考条件和产物时，按允许字段显式提供。SDK metadata 本身不能证明业务目标已完成。证据快照与历史结果独立保存。引用 Trace 不建立或覆盖原始 Run/Trial。

## 任务、权限及恢复

SQLite 保存策略版本、快照、任务、复核、规则、告警和巡检历史。在线 worker 与离线 Run 使用独立执行配额。按稳定样本键随机抽样，按 Agent、版本、任务、Span、状态、异常、耗时和 Token 筛选。快照摘要参与去重。每小时和每日上限在事务内检查。重评分要求幂等键并新建任务。工作进程重启后重新排队进行中的确定性任务，超过限制保留失败原因。Judge 默认关闭，缺少业务授权、可验证成本限额或合适证据时禁用语义调用。Case 候选由复核人员确认发布。

告警用固定统计窗口作连续判断；不足最小有效样本跳过，持续异常合并，满足恢复条件写恢复时间。巡检使用现有单执行槽及版本冻结机制，计划需明确授权隔离环境。调度槽时刻与计划 ID 构成唯一键。执行中心重启后保留原 Run 的历史终态。工作台保持现有回环同源管理权限，SDK Agent 令牌仅适用于 Collector。

## 接口、开发顺序及验收

- P0 在 /api/v1 下提供 monitoring 数据读取、sampling-policies 和 online-evaluations 列表、详情、统计、重评分和候选提交，并接入真实工作台。Trace 查询和 Case 候选池使用已有接口。
- P1 增加 monitoring/rules、monitoring/alerts、在线复核、patrol-plans 和巡检历史。写操作继承本地访问边界，校验参数与幂等键。浏览器刷新只轮询，页面隐藏时暂停。
- 自动化覆盖流量隔离、任务关联、有效样本、分位数、抽样上限、幂等、版本快照、四态、重启、告警、巡检和离线回归。
- 使用已有购物 Mock 的 SDK 实际上报验证监控、异常到 Span、在线评分到 Bad Case、巡检到 Run 报告三个闭环。记录启动方式、测试结果和验收限制。
- 单独数据目录先行验证。回退时保留 Trace 与在线评测 SQLite 文件及正常 Run 历史，旧服务可以继续读取原有格式。

平台未获得授权接入外部真实用户数据、付费 Judge 或生产副作用。验收使用本地主机与无副作用购物 Agent。
