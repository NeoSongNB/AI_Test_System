# 在线评测与监控验收

日期 2026-12-07。验收环境为 Windows、Python 3.13、Node.js 22 本机 Chrome。工作台与无副作用购物 Mock 使用独立本地 HTTP 端口。用临时数据目录保存实际 Collector、在线评测和 Run 数据。浏览器读取正式后端 API，不注入静态结果。

## 三个端到端闭环

| 闭环 | 操作与结果 |
| --- | --- |
| 在线监控 | 购物调用经 Python SDK 产生 2 条 online Trace，归为 1 个业务任务。独立 offline 流量不入统计。库存工具超时触发已完成窗口的失败率规则。浏览器确认异常并跳到确切库存 Span。 |
| 在线评测 | 条件策略选中真实产生的购物 Trace。确定性 Rubric 对实际输出判为 fail。浏览器提交 Bad Case，Case 中心返回 pending 候选。评测记录保留策略版本、评分规则版本和证据快照。 |
| 巡检回归 | 浏览器手动发起沙箱巡检。执行中心运行已发布测试集 v1 并生成真实报告。测试数据导致通过率低于阈值并产生独立的巡检告警。巡检期间在线请求计数保持 2。 |
| 持久化与界面 | 重启同一端口的工作台后，浏览器重读在线评测、候选 ID 和巡检报告。390px 视口正文宽度 390px。检查桌面、手机、异常下钻和巡检截图。 |

## 可复现命令

从仓库根目录执行。Chrome 路径可通过 PROJECT_B_TEST_CHROME 指定。浏览器测试需要 Node.js 22+。告警测试最多等待一个分钟窗结束和一次调度。

```powershell
python -m unittest discover -s tests -v
node tests/test_online_ui.mjs reports/online-acceptance
Push-Location sdk/python
$env:PYTHONPATH = (Join-Path (Get-Location) 'src')
python -m unittest discover -s tests -q
Pop-Location
```

浏览器测试保存 summary.json 与 monitoring.png、evaluation.png、alert-span.png、patrol.png、mobile.png。summary 中保存本次运行实际的 evaluation、alert、candidate 和 patrol Run ID。测试生成物位于 Git 忽略的 reports/。SDK 凭据由本地用例临时生成。语义模型请求数为 0。

## 测试覆盖

工作台 unittest 65 项通过，其中在线中心 9 项。独立 Python SDK unittest 28 项通过。浏览器场景验证了真实 SDK 上报、线上评分、巡检、重启及窄屏。

在线自动化覆盖来源隔离、任务多 Trace 分组、有效样本与分位数、未知 Token/成本、随机和条件抽样、每小时限额、抽样和巡检幂等、策略和 Rubric 冻结、四态、超时一次重试和重启恢复、最小样本、连续触发、冷却、恢复、人工复核关联、候选来源、ExecutionRecord 预览及导入、SDK 重投和冲突计数，以及巡检报告判定。仓库回归包括原有离线评测、Case 中心、Trace 中心及 HTTP Adapter。

## 改动索引

| 位置 | 变更 |
| --- | --- |
| project_b/online_api.py、online_import.py、online_metrics.py | 在线 API、真实运行记录导入、指标聚合和来源筛选。 |
| project_b/online_service.py、online_storage.py、online_policy.py、online_operations.py | 有界评测任务、策略版本、告警及巡检持久化。 |
| project_b/trace_store.py、service.py、api.py | Collector 投递统计、Run 来源及在线路由。 |
| examples/seven_dimensions/server.py、web/project-b/ | 工作台生命周期、新入口、四个 Tab、弹窗和响应式样式。 |
| tests/test_online_center.py、tests/test_online_ui.mjs | 自动化验收、真实浏览器回归及运行证据。 |
| README.md、docs/、.env.example | 操作流程、后端、数据、API、规格、验收与保留期限。 |

## 部署边界

- 评分复用已发布 Case 所含声明式 Rubric。独立 Evaluator 发布中心、允许线上请求使用的 Judge 策略和非零成本额度需专门集成。人工复核进入待处理队列，实际标注与出具人工判定由后续复核中心承担。
- Workbench 采用本机同源管理授权。Collector 令牌按 Agent 限定。跨租户的 Web 用户与 Agent 级读取权限由后续账号系统提供。
- 外部真实业务接入和付费 Judge 尚未联调。全量采集覆盖率依赖业务侧全量任务计数。本地任务完成率只使用已核实导入的业务 Outcome。已提交候选或待人工复核所引用的证据会保留。
