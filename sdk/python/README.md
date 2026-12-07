# Project B Python Agent SDK

用 `@client.trace()` 采集 Python 函数的执行信息，并将已完成的 Span 后台上报到 Trace Collector。SDK 可以独立安装，支持 Python 3.10+，运行时仅依赖标准库。

## 在其他 Agent 项目中安装

在 Agent 项目的 Python 环境中执行以下命令。需要 Git，命令从 GitHub 安装固定版本 `0.1.0`。PyPI 发布待完成。

```bash
python -m pip install "git+https://github.com/NeoSongNB/AI_Test_System.git@a12f35623fde296240feb46e372e82be82cb6c3c#subdirectory=sdk/python"
```

可将 [给编程 AI 的接入说明](docs/ai-integration.md) 整段复制到 Agent 仓库的编程 AI 对话中。

## 安装并运行本地示例

在项目 B 仓库根目录执行。先为两个终端设置同一个本地测试用环境变量 `PROJECT_B_TRACE_API_KEY`。

```powershell
python -m pip install ./sdk/python
python sdk/python/examples/mock_collector.py --port 8790
```

在另一个终端执行。示例依次运行在线 Trace 和关联 Run/Trial 的评测 Trace。

```powershell
python sdk/python/examples/agent.py
$headers = @{ "X-API-Key" = $env:PROJECT_B_TRACE_API_KEY }
Invoke-RestMethod -Headers $headers -Uri http://127.0.0.1:8790/mock/traces/example-agent/demo-trace
```

评测 Trace 有 3 个 Span，包括一个根节点、两个并发子节点。查看响应的 `children_by_span_id` 可核对父子关系，`complete` 表示 Collector 已收到结束标记与全部预期 Span。

## 在自己的 Agent 中埋点

一个服务进程通常复用一个 Client。按需给入口、工作流、工具或检索函数添加装饰器。

```python
import os

from project_b_agent_sdk import Client

client = Client(
    endpoint=os.environ["PROJECT_B_TRACE_ENDPOINT"],
    api_key=os.environ["PROJECT_B_TRACE_API_KEY"],
    agent_id="inventory-agent",
    agent_version="2.1",
)

@client.trace("lookup", "retrieval")
def lookup(item_id):
    client.set_span_metadata({"source": "local-catalog"})
    return {"item_id": item_id, "available": True}

@client.trace("answer", "agent")
def answer(item_id):
    return lookup(item_id)

online_result = answer("A42")

with client.trace_context(run_id="run-123", trial_id="trial-1", trace_id="trace-abc"):
    evaluation_result = answer("A42")

client.close()
```

- `trace(name=None, node_type="function", metadata=None)` 支持普通函数和 `async def` 协程。默认节点名取函数限定名。可用 `agent`、`llm`、`tool`、`skill`、`workflow`、`function`、`retrieval`、`custom`，也可直接填写自定义类型。生成器和异步生成器的迭代生命周期在当前版本采集范围之外。
- `trace_context_from_headers(request.headers)` 可接入评测调度方传来的请求头。Run 和 Trial 成对传递，Trace ID 省略时由 SDK 生成。Run/Trial 只传其一，或关联字段非法、重复时，该作用域禁用采集，业务照常执行。两者均省略时按在线场景上报。 [上下文协议](docs/protocol-v1.md#评测上下文)
- `current_context()` 读取当前任务的只读上下文。显式作用域内，未进入埋点时 `span_id` 为空。同一作用域的嵌套和并发调用共享 Trace ID，并各自生成 Span ID。异步任务在作用域退出前等待完成时可获得完整记录。已开始的 Span 即使晚于作用域结束仍会上报，在作用域结束后才开始的继承任务会跳过埋点。原生新线程需要应用侧显式传递上下文。
- `set_span_metadata({...})` 合并当前任务内的键，运行时同名键优先于装饰器初始值。需为并发分支记录独立数据时，给各分支函数埋点。
- `flush(timeout=5)` 等待调用前已排队的记录尝试发送，`close(timeout=5)` 停止采集并等待后台发送。布尔返回值表示是否在等待期内处理完毕，送达结果看 `client.stats`。超时后可再次等待。异步应用可通过 `await asyncio.to_thread(client.flush)` 或 `await asyncio.to_thread(client.close)` 避免阻塞事件循环。

## 配置与隐私

| 参数 | 默认值 | 行为 |
| --- | --- | --- |
| `endpoint`、`api_key`、`agent_id` | 启用时必填 | Collector origin 或完整上报 URL、鉴权凭据、Agent ID。HTTPS 验证服务端证书 |
| `agent_version` | 省略 | 当前 Agent 的版本标签 |
| `enabled` | `True` | 设为 `False` 关闭采集，此时可省略地址和密钥 |
| `capture_input`、`capture_output`、`capture_error` | 均为 `False` | 按需开启参数、返回值、异常类型及消息。执行状态始终采集 |
| `timeout` | 2 秒 | 单次请求的连接与收发超时，DNS 解析时限由系统控制 |
| `queue_size` | 1024 | 待发送记录容量，满后丢弃新记录。最多另有一批正在发送 |
| `batch_size` | 32 | 每批记录上限，范围为 1–128。设为 1 可逐条发送 |
| `flush_interval` | 0.5 秒 | 首条记录入队后触发发送的等待时间，达到批大小时提前发送 |
| `max_retries`、`retry_backoff` | 2 次、0.1 秒 | 首次失败后可重试次数和指数退避的初始间隔 |
| `max_field_bytes` | 8192 字节 | 单字段的 UTF-8 JSON 预算，范围为 128–12288 |
| `field_processor` | 省略 | 函数 `(field, value) -> value`，处理已脱敏的 JSON，结果会再次过滤和检查 |

非法 Client 配置会在初始化时抛出 `ValueError`。埋点期间的采集、序列化和 HTTP 故障由 SDK 隔离，原函数的返回值和异常按原样交给调用方。后台统计的 `accepted`、`sent`、`failed`、`dropped` 以 Span 或结束记录为单位。输入、输出和异常详情开启前，按业务数据分类筛选允许上报的字段。内置脱敏识别常见凭据字段、部分凭据文本格式和当前配置的 API Key。

标量、对象和数组都是合法的 JSON 数据。元组转换为数组。循环引用、不可序列化对象和截断内容标为 `{"_trace_sdk":"cycle"}`、`{"_trace_sdk":"unsupported"}`、`{"_trace_sdk":"truncated"}`，部分长字符串标记可保留脱敏后的 `prefix`。SDK 对字符串、容器层数、元素数量和编码字节数设限。对自定义业务对象，可以显式提取所需 JSON 放入 Span metadata。

## 测试与发布

在 `sdk/python/` 下执行以下命令。测试使用通用模拟函数和回环 HTTP。

```powershell
python -m pip install .
python -m unittest discover -s tests -v
```

[HTTP 上报协议](docs/protocol-v1.md) · [自动化测试报告](TEST_REPORT.md) · [打包和发布说明](RELEASE.md)


## 连接正式工作台

1. 在工作台注册 HTTP Agent。记下真实的 `agent_id`。
2. 在工作台进程环境设定 `PROJECT_B_TRACE_KEY_REFS`。例如 `{"inventory-agent":"PROJECT_B_TRACE_INVENTORY_KEY"}`，键是 Agent ID，值是保存该 Agent 专用密钥的环境变量名。密钥变量须在启动工作台前已经注入，同一密钥只能绑定一个 Agent。
3. 在 Agent 的运行环境设置 `PROJECT_B_TRACE_ENDPOINT`（同机可用 `http://127.0.0.1:8765/api/v1/traces`）和 `PROJECT_B_TRACE_API_KEY`。两侧配置同一密钥，Agent 的 `Client(agent_id=...)` 使用注册 ID。远程 Agent 需要网络可达的受控 HTTPS 上报入口。
4. 同步入口可直接用 `client.trace_context_from_headers(request.headers)` 包裹已埋点的调用。异步 HTTP 提交应将三项请求头与任务参数一起保存，在实际执行的 worker 中绑定上下文。
5. 启动一次本地评测。Trace 中心可核对 Agent、Run、Trial、节点和采集完整性。历史报告中的链接使用其固定证据快照。 [正式 Collector 与浏览器演示](../../docs/trace-center-verification.md)

支持将 `model_name`、`tool_name`、`skill_name`、`token_usage` 按需写入 Span metadata。根 Span 可使用明确统计的 `token_usage.total_tokens`。采集 Input、Output、Error 继续默认关闭。
