# AI_Test_System · Agent 评测工作台

项目 B 可通过同步或异步 HTTP 执行外部 Agent，也支持 Fixture 和导入已有执行记录。工作台固定 Agent、测试集与用例版本，采集每轮输出和可选证据，通过确定性断言与可选 LLM Judge 生成七维报告。历史运行支持比较与重新评分。新数据目录为空。

## 启动

使用 Python 3.10 或更高版本。后端依赖 Python 标准库，工作台使用原生 HTML、CSS 和 JavaScript。两者共用一个本地端口。

```powershell
python examples/seven_dimensions/server.py
```

打开 [本地工作台](http://127.0.0.1:8765/)。默认数据目录为 Git 忽略的 reports/project_b。使用 --project-b-data 指定隔离目录，使用 --port 指定端口。

## 使用流程

1. 在「测试集管理」创建 Case，填写输入或多轮 turns、expected 和 checks。创建测试集时引用 Case ID，也可以导入含内嵌 Case 的测试集 JSON。
2. 在「开始评测」选择执行模式。外部 Agent HTTP 模式使用「Agent 管理」注册的 Agent 与配置版本，可选择测试集版本、重复次数和 Judge。Fixture 可按 Case 提交模板，执行记录模式按 Case 和 repeat_index 提交每次实际记录。
3. 在运行详情查看 Case 场景、七维职责、检查名称与目的、预期和实际值、判定原因及证据。检查支持卡片/列表、过滤和统一选择执行次数。在单题的「执行轨迹」切换卡片和 JSON 视图；可从引用跳转到具体事件。报告可下载 JSON 或独立打开 HTML。
4. 从历史选择两次运行比较。重新评分会复用已保存的执行记录，并生成独立的新报告。

Judge 默认关闭。启用后，默认裁判为火山方舟的 doubao-seed-2-1-lite-260915。将凭据写入本机 .env 的 PROJECT_B_JUDGE_API_KEY。文本检查传入文本证据，图片检查通过 image_refs 指定执行记录中的图片证据。Judge 超时或证据无效时保留 unknown。

### 评测可解释性

- Case 可填写可选的 explainability（版本 1、scenario_goal、按 check_id 关联的 name/purpose/可选不适用原因）。在用例编辑器预览并编辑说明；导入套题时由后端校验和提示描述完整性。旧套题仍然可用，未填写目的会明确提示，不产生猜测的业务解释。
- 在「开始评测」可以直接导入套题 JSON、预览标准、选择已接入的 HTTP Agent 与版本并运行；执行记录/Fixture 模式仍接受对应的执行数据文件。
- 新报告使用本次运行冻结的有效标准；旧报告按已存证据降级而不回写。重评分使用新标准与原执行记录。解释层只读原判定，不改变判断、统计、比较 gate，也不调用 LLM 生成说明。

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

外部 Agent 可以为 Python 函数手动添加 Trace 埋点，并通过 HTTP 上报 Span。SDK 独立安装，运行时仅使用 Python 标准库。本阶段使用独立 Mock Trace Collector 验证上报协议。现有工作台继续从 HTTP Agent 的业务响应读取评测证据。

[SDK 安装与接入](sdk/python/README.md) · [给编程 AI 的接入说明](sdk/python/docs/ai-integration.md) · [Trace 上报协议](sdk/python/docs/protocol-v1.md) · [SDK 测试报告](sdk/python/TEST_REPORT.md)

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
