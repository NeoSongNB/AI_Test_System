# 项目 B 第一阶段验收记录

验收日期为 2026-12-02。自动化测试使用独立临时目录和本地回环网络。启动默认数据目录时，工作台保持空状态。

| 验收项 | 实际验证结果 |
| --- | --- |
| P0 基础数据 | 创建、查询、修改、冻结和删除 Suite 版本。创建、修改和冻结 Case。输入列表独立于评测标准，旧快照和旧报告仍可读取 |
| P1 运行器 | 顺序处理多 Case、多轮和重复执行。执行错误或单题评分异常后继续，任务进度随结果落盘更新。服务重启保留部分结果并恢复幂等响应 |
| P2 执行记录 | 保存字符串、嵌套对象和数组输出。保持原始输入、顺序、Trace 和观测区别。拒绝错序、重复 Trace、无效类型和超限输入。未知 Token 与成本保留 null |
| P3 规则与七维 | 八种声明式检查、两种嵌套路径、多轮证据、四态、七维与两类通过率均纳入测试 |
| P4 Judge | 本地 HTTP 替身验证结构化评分、模型覆盖、坏 JSON、无效引用、超时、关闭状态和费用统计。确定性结果独立保存 |
| P5 报告 | 验证整体统计、单题与重复结果、HTML 转义、JSON 导出、持久化报告和旧格式读取 |
| P6 历史与回归 | 验证同条件比较、不可比标记、共享记录重评分、原文件内容不变及重启后查阅 |
| P7 端到端 | 使用虚构单轮、多轮、结构化输出、规则失败、语义评分、缺证据、双重复及模拟 HTTP 超时。执行 Fixture、导入和重评分并独立生成报告 |

```powershell
python -m unittest discover -s tests -v
python -m compileall -q project_b examples tests
node --check examples/seven_dimensions/web/project-b/app.js
python tests/test_phase1.py --demo reports/phase1-demo
```

25 项自动化测试通过。Chrome 复验移动端空状态、创建 Case 和 Suite、派生版本、查看检查项、Fixture 双重复、选择某次执行、导入记录、JSON/HTML 报告、重评分和历史对比。

演示任务覆盖 4 个启用 Case 和 8 次 Fixture 执行。两次执行异常是明确标注的虚构输入，裁判的两次请求发往本地 HTTP 替身。通过率与覆盖率以导出报告为准。

## 待实施或验收

- 真实 LLM Judge 供应商联调与账单核对尚待执行。
- 外部 HTTP Agent Adapter、Agent Registry、SDK、Trace Collector 和 OpenTelemetry 属于后续阶段。
- 自动优化外部 Agent、分布式调度和多 Agent 并发未纳入第一阶段。
