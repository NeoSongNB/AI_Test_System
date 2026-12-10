---
name: project-b-agent-integration
description: Connect a user's existing Python Agent to Project B evaluation and monitoring through its HTTP execution endpoint and the Project B Trace SDK. Use when asked to register an Agent, instrument its real execution, map public Case inputs, enable online Trace collection, or verify the integration.
---

# Project B Agent 接入

目标：让原有 Agent 能被平台主动调用，并把真实运行证据发送给平台。除此之外，不改写业务逻辑、评测标准、Prompt 或部署。

## 1. 先确认接入信息

- 检查仓库的依赖管理、真实业务入口、同步/异步生命周期和已有 HTTP 接口。
- 从用户或项目 B 管理方取得平台 Collector 地址、注册 Agent ID、Agent 版本、执行 origin、鉴权方式、测试环境及数据授权；缺少信息则明确列出，不猜地址、凭据、业务字段。
- 若 Agent 暂无 HTTP API，按项目现有框架添加薄 HTTP 入口，只转发真实业务函数。不要伪造回复来冒充真实接入。
- 核对 public Case 输入、候选响应字段及预期证据。评测答案、Rubric 和 Judge 配置不得发给 Agent。

参考当前工作台的 [HTTP + SDK 接入指南](https://github.com/NeoSongNB/AI_Test_System/blob/main/docs/agent-integration-guide.md) 与 [Trace 协议](https://github.com/NeoSongNB/AI_Test_System/blob/main/sdk/python/docs/protocol-v1.md)。

## 2. 保持真实执行通道可用

- 同步 HTTP：提供固定 POST 路径；只接受业务输入，返回实际输出及可选可信观测数据。确认超时、错误、会话处理符合 Agent 现有行为。
- 异步 HTTP：POST 返回任务 ID，GET 返回实际运行状态或结果；使用真实任务状态映射。提交阶段保存平台关联请求头，实际执行的 worker 内恢复关联上下文。不自动重试业务 POST。
- 生成注册 JSON，选择 `sync_http` 或 `async_http`，使用真实 `base_url`、请求/响应映射、会话模式与超时；鉴权仅填 `secret_ref` 环境变量名。不提交密钥或任意更改平台的地址安全限制。

## 3. 通过 Python SDK 采集证据

在 Agent 自己的 Python 环境中，从已经审阅且固定的项目 B 仓库提交安装 SDK（把示例中的 REVISION 换为实际提交哈希，或安装已审阅的本地 sdk/python 路径）。

```bash
python -m pip install "git+https://github.com/NeoSongNB/AI_Test_System.git@REVISION#subdirectory=sdk/python"
```

每个服务进程复用一个 Client。优先使用原有配置机制，凭据从环境注入：

```python
import os
from project_b_agent_sdk import Client

endpoint = os.environ.get("PROJECT_B_TRACE_ENDPOINT")
key = os.environ.get("PROJECT_B_TRACE_API_KEY")
if bool(endpoint) != bool(key):
    raise ValueError("Collector endpoint and key must be configured together")
client = Client(
    endpoint=endpoint, api_key=key, enabled=bool(endpoint and key),
    agent_id=os.environ["PROJECT_B_AGENT_ID"],
    agent_version=os.environ["PROJECT_B_AGENT_VERSION"],
)

@client.trace("run_agent", "agent")
def traced_entry(message):
    return real_entry(message)  # replace with validated existing business entry
```

在实际入口内添加 `agent` 根 Span；按需添加 `llm`、`tool`、`skill`、`workflow` 等子 Span。保留原函数签名、返回值、异常及同步/协程行为。
SDK 输入、输出和异常详情默认关闭；只有经数据方审核才开启允许字段或使用 `field_processor`。不得上报凭据、个人敏感数据、内部思维链。模型/工具名、真实 Token 统计可用 `set_span_metadata` 写入；无证据时留空。

## 4. 正确区分离线与在线

- 平台发起评测时，在真实业务入口执行前调用 `with client.trace_context_from_headers(request.headers):`，保留所有 SDK 协议关联头。不要另造 Run/Trial/Trace ID；异步任务在 worker 实际执行时绑定本次请求的头。
- 用户自行发起的、明确获准采集的真实业务请求：不创建 Run/Trial，使用 `client.trace_context(metadata={"traffic_source": "online", ...})`；可附上真实的业务 task_id、task_type、environment_id、task_phase。不要把测试、fixture 或巡检流量伪装为在线业务。
- `flush()` 只表示发送尝试已结束，不表示 Collector 接收。查看后台统计并核对平台 Trace 记录；异步环境可用 `asyncio.to_thread` 等待。服务关闭时调用 `close()`。

## 5. 验收与交付

1. 先确认用户批准改动，在测试／隔离环境中运行真实入口；仅使用获准的外部模型和数据。无授权时仅做静态检查或无模型 Mock 测试并明确标注。
2. 在 Agent 注册页配置实际 HTTP 映射。启动一条离线 Case，核对业务 HTTP 响应、Trace 根/子 Span 与 Run/Trial/Trace 对齐。
3. 通过同一 Agent 正常入口发起独立业务请求，确认其 Trace 无 Run/Trial、metadata.traffic_source=online，在线监控能读取。
4. 若评分依据尚不完整，显示 unknown，不能以 HTTP 200、Trace 成功或自报状态代替独立业务 Outcome。
5. 输出：改动文件、注册 JSON（无凭据）、运行命令、实际观察到的 Trace/Run ID、未验证场景及阻塞。不得把静态检查、伪造结果或 Mock 通过报告成真实 Agent 联调成功。
