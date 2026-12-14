# AI_Test_System · Agent 评测工作台

项目 B 可通过同步或异步 HTTP 执行外部 Agent，也支持 Fixture 和导入已有执行记录。工作台固定 Agent、测试集与用例版本，采集每轮输出和可选证据，通过确定性断言与可选 LLM Judge 生成七维报告。历史运行支持比较与重新评分。新数据目录为空。

## 启动

使用 Python 3.10 或更高版本。FastAPI 由 Uvicorn 运行，与原生 HTML、CSS 和 JavaScript 工作台共用本地端口。

```powershell
python -m pip install -r requirements.txt
python examples/seven_dimensions/server.py
```

打开 [本地工作台](http://127.0.0.1:8765/)。默认数据目录为 Git 忽略的 reports/project_b。使用 --project-b-data 指定隔离目录，使用 --port 指定端口。

正式工作台从当前服务读取数据。Agent 管理可复制 SDK 安装和接入说明并查看 Collector 收到的 Trace，运行历史可跨测试集筛选实验，已完成的运行可选择已发布的 Evaluator 重新评分。红色「后端接口未实现」提示位于受影响的操作旁。

### 使用 PostgreSQL 的本地部署

在本机 `.env` 中设置独立的 `PROJECT_B_POSTGRES_PASSWORD`，再执行：

```powershell
docker compose up --build
```

Compose 使用持久化卷，并先运行独立的 Alembic 迁移服务。Trace 与在线评测写入 PostgreSQL。Agent、Case、评测集、离线 Run、执行记录和报告继续保存在工作台卷。当前部署面向本机单人使用，API 端口只绑定宿主机回环。

也可以为本机工作台配置 `PROJECT_B_DATABASE_URL`，执行 `python -m alembic upgrade head` 后启动。切换前停止源工作台，使用以下工具检查引用、备份和导入 Trace 与在线 SQLite 数据。离线 JSON 目录及报告沿用原路径。

```powershell
python -m project_b.migrate_centers --source reports/project_b --dry-run
python -m project_b.migrate_centers --source reports/project_b --backup-dir reports/centers-backup
```

运行进度采用 SSE，连接异常时工作台会恢复订阅或轮询状态。健康检查位于 `/health/live` 和 `/health/ready`。

[基础设施规格](docs/infrastructure-spec.md) · [实施与验收](docs/infrastructure-verification.md)

## 使用流程

1. 在「Case 中心」手动创建或导入 Case，填写输入、运行条件和可执行检查。新建评测集草稿，选择评测范围和样本类型，添加指定版本的 Case 后发布。
2. 在「开始评测」选择执行模式。外部 Agent HTTP 模式使用「Agent 管理」注册的 Agent 与配置版本，可选择测试集版本、重复次数和 Judge。Fixture 可按 Case 提交模板，执行记录模式按 Case 和 repeat_index 提交每次实际记录。
3. 在运行详情查看 Case 场景、七维职责、检查名称与目的、预期和实际值、判定原因及证据。检查支持卡片/列表、过滤和统一选择执行次数。在单题的「执行轨迹」切换卡片和 JSON 视图；可从引用跳转到具体事件。报告可下载 JSON 或独立打开 HTML。
4. 从历史选择两次运行比较。重新评分会复用已保存的执行记录，并生成独立的新报告。

Judge 默认关闭。启用后，默认裁判为火山方舟的 doubao-seed-2-1-lite-260915。将凭据写入本机 .env 的 PROJECT_B_JUDGE_API_KEY。文本检查传入文本证据，图片检查通过 image_refs 指定执行记录中的图片证据。Judge 超时或证据无效时保留 unknown。

### Case 中心

- 发布会冻结 Case 版本、检查和评测标准。标准引用使用 `rubric_refs: [{"rule_version_id": "已有规则版本 ID"}]`。通过版本历史对比或派生新草稿。Case 中心的执行入口仅列出已发布版本，历史测试集可继续使用原工作台入口。
- HTTP Agent 的请求映射可读取 `case.input`、`case.context`、`case.environment`（取自 `environment.public`）、`turn.input` 及配置允许的会话信息。预期、检查、规则和来源保存在评测侧。
- AI 辅助生成使用独立的 `PROJECT_B_CASE_GENERATOR_BASE_URL`、`PROJECT_B_CASE_GENERATOR_MODEL`、`PROJECT_B_CASE_GENERATOR_API_KEY` 及可选的 `PROJECT_B_CASE_GENERATOR_API`（默认 `chat_completions`，也支持 `responses`）。一次请求可生成 1–8 道候选，支持编辑、重新生成单条和确认入库。
- 候选池支持 Run/Trial 提取、外部记录导入及用户反馈。审核时可修改任务和预期，批准入库时可指定评测集草稿。在线评测和异常详情可直接把真实样本提交至候选池，审核后再纳入评测集草稿。

### 评测可解释性

- Case 可填写可选的 explainability（版本 1、scenario_goal、按 check_id 关联的 name/purpose/可选不适用原因）。在用例编辑器预览并编辑说明；导入套题时由后端校验和提示描述完整性。旧套题仍然可用，未填写目的会明确提示，不产生猜测的业务解释。
- 在「开始评测」可以直接导入套题 JSON、预览标准、选择已接入的 HTTP Agent 与版本并运行；执行记录/Fixture 模式仍接受对应的执行数据文件。
- 新报告使用本次运行冻结的有效标准；旧报告按已存证据降级而不回写。重评分使用新标准与原执行记录。解释层只读原判定，不改变判断、统计、比较 gate，也不调用 LLM 生成说明。

## 在线评测与监控

1. 在「Agent 管理」注册 Agent。为 SDK 生产者配置 Agent 独立的 Collector 令牌引用。真实业务 Trace 带 `metadata.traffic_source="online"`，同时省略 Run/Trial；可传可信的 `task_id`、`task_type`、`environment_id` 和最终阶段 `task_phase="final"`。Collector 使用现有 SDK v1。
2. 打开「在线评测与监控」。在线监控按 Trace 显示调用状态、P95、Token、成本、采集质量和模型、Skill、Tool 明细。业务任务完成率仅使用已核实的 Outcome。另可预览并导入实际执行记录。
3. 在「在线评测」创建策略并选择已发布评测集中的声明式检查。Worker 评分已有证据并固定策略、评测器及证据快照。可查看失败 Rubric、下钻 Trace、重评分、提交复核或加入 Case 候选池。
4. 在「异常管理」配置阈值。「巡检管理」通过现有执行中心主动运行已发布的测试集，保存关联 Run 与报告。在本机测试环境或沙箱授权执行。

使用无外部模型调用的本地购物 Agent 运行验收。Node.js 22+ 和 Chrome 用于浏览器用例。

```powershell
python -m unittest discover -s tests -p test_online_center.py -v
node tests/test_online_ui.mjs reports/online-acceptance
```

[实施规格](docs/online-evaluation-monitoring-spec.md) · [联调验收](docs/online-evaluation-monitoring-verification.md)

## 本地 HTTP Agent 演示

另开终端启动独立 Mock 服务，再按需生成同步或异步配置。

```powershell
python examples/mock_agents/shopping_agent_server.py --port 8787
```

```powershell
python examples/mock_agents/configure.py --port 8787 --adapter sync_http
python examples/mock_agents/configure.py --port 8787 --adapter async_http
```

把输出的 JSON 粘贴到「Agent 管理」注册。随后「导入套题」选择 [购物套题](examples/mock_agents/shopping-suite.json)，在「开始评测」选择外部 Agent HTTP 并发起运行。将真实 Agent 的地址、接口、映射和凭据引用替换为其实际配置即可接入。 [HTTP Agent 接入指南](docs/agent-integration-guide.md)

## 通用 Python Agent SDK

外部 Agent 可以为 Python 函数手动添加 Trace 埋点，并通过 HTTP 上报 Span。SDK 独立安装，运行时仅使用 Python 标准库。正式工作台的 Collector 接收 SDK v1 上报，并与 HTTP 业务响应证据一起展示在 Trace 中心。一次 Trial 可关联多个调用轮次。评测历史以固定证据快照为准。

[SDK 安装与接入](sdk/python/README.md) · [给编程 AI 的接入说明](sdk/python/docs/ai-integration.md) · [Trace 上报协议](sdk/python/docs/protocol-v1.md) · [SDK 测试报告](sdk/python/TEST_REPORT.md)

[Agent 接入 Skill](skills/project-b-agent-integration/SKILL.md) · [用户自备模型的外部 Agent 参考实现与联调步骤](examples/external_agents/README.md)（按授权端点及预算启动）。

## Trace 中心

启动工作台后打开「Trace 中心」，可按 Agent、Run、Trial、来源和完整性筛选记录，浏览调用树与时间线，导入或导出脱敏 JSON。评测报告可定位到固定快照的 Span。 [设计规格](docs/trace-center-spec.md) · [配置和端到端演示](docs/trace-center-verification.md)

## 阶段二集成验收

真实方舟豆包驱动的独立 FAQ Agent 已用于 HTTP 批量离线评测、SDK Trace、在线抽评和告警。Evaluator 迭代使用同一批执行证据完成归因、Case 回流、草稿重评分、校准对比、审核与发布。Agent 版本回归使用独立 HTTP Mock 验证。 [验收记录和复现步骤](docs/stage2-integration-acceptance.md)

## 验证和演示

```powershell
python -m unittest discover -s tests -v
node tests/test_external_ui.mjs reports/phase2-browser-demo
python tests/test_phase1.py --demo reports/phase1-demo
```

浏览器验收需要 Node.js 22 或更新版本和 Chrome，使用独立 Mock Agent 和新数据目录。第一阶段演示导出 Fixture、导入记录和重评分三套报告及评分对比。两套演示使用本地测试服务。

[后端架构与工作流](docs/backend-architecture.md) · [API 契约](docs/api-contract.md) · [核心数据结构](docs/data-model.md) · [第一阶段验收记录](docs/phase1-verification.md) · [第二阶段 Spec](docs/phase2-spec.md) · [第二阶段验收记录](docs/phase2-verification.md)

[七维评测 Explainability 验收记录](docs/explainability-verification.md)

## 执行轨迹详情

- 在评测结果的单题详情中按执行次数查看轨迹，默认显示卡片视图。
- 卡片按实际步骤顺序排列，记录有阶段或角色字段时据此分组。支持逐条展开和组内全部展开，查看对话、工具名称、调用参数及返回结果。
- 两种视图读取同一份已保存的执行轨迹。历史记录按现有字段展示，并区分「未采集轨迹」和「已采集，零条事件」。

[Youtu-Agent 轨迹分析前端](https://github.com/TencentCloudADP/youtu-agent/tree/main/frontend/exp_analysis) · [执行记录数据结构](docs/data-model.md#executionrecord)
