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

## 阶段二真实本地模型联调（2026-12-10）

在隔离数据目录运行 FastAPI 工作台和独立 FAQ Agent，均监听本机。FAQ Agent 通过 `http://127.0.0.1:11434/v1/chat/completions` 使用本机已缓存的 Ollama `qwen3.5:4b-study` GGUF。模型实际推理 3 次，全部使用虚构校园资料。云端、付费模型和 LLM Judge 调用均为 0。

| 验收 | 实际记录 |
| --- | --- |
| 批量离线 HTTP 评测、SSE | Run `65c11e9bf02144479fce690cb3037321`，两道 Case 分别为 1 通过、1 失败。失败来自图书馆回答缺少要求的来源标识。 |
| 离线 Trace | Trace `a49e57412f5b4e2190f7fd42ac1ddc9a` / Trial `83a0037a55ab48af924890585be217fd`，Trace `ad0005063e4c4d79af958bbb75e1dca3` / Trial `ec04debdb95442e0ac46bf9f462cf136`。两条均采集完整，根 Agent Span 下为 FAQ Skill，Skill 再关联检索 Tool 与真实 LLM。 |
| 在线监控与抽评 | 直接请求 Agent 产生独立在线 Trace `c70d4a04b0a14f6485e010ec1c67d8fd`。无 Run 或 Trial 上下文。在线计数为 1，面板可下钻四类 Span。评测 `f27ca352e73444a7ad7cde65022b3869` 的引用 Rubric 失败，证据指向实际根 Span。 |
| Bad Case 回流与告警 | 自动创建待审核候选 `33ff49ef5ebb42329697caa5bef141c8`。隔离 P95 规则产生告警 `a960135cc83444ca94e0a8b3db22d283`，观测 9789 ms，已通过 API 确认。 |
| 重启与浏览器 | 使用同一验收数据副本启动工作台，核对报告内容 SHA-256 一致，打开在线监控、评测详情、告警、四类 Span。数据及截图保存在本地忽略目录 `reports/stage2-real-agent/`。 |

真实调用期间复现子 Span 先到、根 Span 尚未结束时被标为部分采集，导致一次过早的未知评分和后续正式评分。Collector 现在将尚未收到结束记录、尚未封存的 Trace 标为采集中。在线抽样等待同一业务任务中正在采集的 Trace。回归用例经 HTTP 分批上传，在子 Span 先到时得到 0 次评分，补齐根 Span 和结束记录后只产生 1 次完整评分。留存的真实调用数据保留修复前的原始评测历史。

如需复现，按 [FAQ Agent 接入指南](../examples/external_agents/README.md) 启动工作台和 FAQ Agent。若已有获准使用的同一 Ollama 本地模型，可将 Agent 模型地址设为上述回环地址。为图书馆 Case 增加一个必过 `contains` 检查，路径为 `output.message`，预期包含 `[demo-library-1]`。发布包含两道 Case 的评测集后运行批量离线评测，再建立任务类型为 `reference-faq` 的条件抽样、启用 Bad Case 回流，并直接调用一次图书馆 FAQ。模型输出可能变化，Case 按实际正文判定。可在隔离环境对该 Agent 设置 1 分钟窗、最小样本 1 的 P95 告警，等待完成窗口后查看告警证据。

```powershell
$env:PYTHONPATH = 'sdk/python/src'
python -m unittest -v examples.external_agents.test_reference_agent
python -m unittest discover -s tests -p test_online_center.py -v
python -m unittest discover -s tests -p test_trace_center.py -v
node tests/test_online_ui.mjs reports/stage2-agent-online-browser
```

阶段二模块检查通过 FAQ 6 项、在线中心 10 项、Trace 中心 8 项、SDK 28 项。浏览器重跑了真实本地模型数据的详情读取，也用现有购物 Mock 检查了候选审核、工具告警、巡检、重启和 390 px 窄屏。真实生产流量和外部付费模型仍待授权联调。
