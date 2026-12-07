# 给编程 AI 的接入说明

请在当前 Python Agent 项目中接入项目 B 的 Trace SDK。目标是用项目原有入口运行一次 Agent，并在指定 Collector 上确认收到完整 Trace。

1. 先读当前项目的依赖文件、Agent 入口和已有测试，找出初始化、请求处理与关闭位置。按当前项目的方式管理依赖。在 Agent 自己的 Python 环境中安装，有 Git 即可从 GitHub 安装当前固定版本。

   ```bash
   python -m pip install "git+https://github.com/NeoSongNB/AI_Test_System.git@a12f35623fde296240feb46e372e82be82cb6c3c#subdirectory=sdk/python"
   ```

2. 从 `project_b_agent_sdk` 导入 `Client`，每个服务进程复用一个 Client。读取环境变量 `PROJECT_B_TRACE_ENDPOINT` 和 `PROJECT_B_TRACE_API_KEY`，用当前项目稳定的 Agent ID 初始化。未配置时使用 `Client(agent_id=..., enabled=False)`，保持 Agent 可启动。把鉴权凭据留在运行环境，保持 `capture_input`、`capture_output`、`capture_error` 的默认关闭状态。
3. 给一次完整 Agent 调用的入口加 `@client.trace("run_agent", "agent")`，按需在主要工具、检索或工作流函数加装饰器。沿用函数签名、同步或异步方式、返回值与异常传播。若入口收到平台传入的 `X-Project-B-Run-Id`、`X-Project-B-Trial-Id` 或 `X-Project-B-Trace-Id` 请求头，在调用埋点函数时使用 `with client.trace_context_from_headers(request.headers):`；普通在线调用直接进入装饰后的入口。Run 和 Trial 成对传入。异步 HTTP Agent 应在提交任务时保存关联头，并在实际 worker 执行埋点入口时绑定上下文。
4. 先展示代码改动供审核。审核后用项目 B 正式工作台 Collector 或用户指定的 SDK 隔离测试 Collector 运行一次无模型调用的样例。用 `client.flush()` 等待发送，在现有关闭流程调用 `client.close()`。异步服务在事件循环中等待时可用 `await asyncio.to_thread(client.flush)` 和 `await asyncio.to_thread(client.close)`。通过 Collector 中的 Trace 核对 Agent ID、根 Span、已埋点子 Span 和关联字段。`client.flush()` 返回 `True` 表示已完成发送尝试，需结合 `client.stats` 和 Collector 记录确认接收。
5. 汇报改动文件、埋点入口、测试命令和实际观测到的 Trace。缺少 Collector 时，写清本地验证覆盖范围和外部联调所需的信息。

SDK API、Mock 启动和完整示例可查阅 [SDK README](https://github.com/NeoSongNB/AI_Test_System/blob/main/sdk/python/README.md)。
