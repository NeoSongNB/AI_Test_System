# Trace Collector HTTP 协议 v1

## 与项目 B 现有接口的兼容性

工作台现有的 Agent 适配器从业务响应映射 `observation.trace`，事件结构为 `id`、`seq`、`type`、`data`。SDK 采用独立的 Trace/Span 协议和写入接口。注册 Agent、运行评测、旧记录与报告沿用现有契约。工作台注入关联请求头，正式 Collector 使用同一协议处理持久化上报。关联上报必须匹配评测调度端预分配的 Agent、Run、Trial 和 Trace。独立 Mock 仍可用于 SDK 开发。 [现有工作台 API](../../../docs/api-contract.md)

## 请求和鉴权

- 方法与路径为 `POST /api/v1/traces`。
- `Content-Type: application/json`，请求体为 UTF-8 JSON，携带正确的 `Content-Length`。
- `X-API-Key` 携带 Collector 授权的密钥，使用 1–1024 个 ASCII 可见字符。Mock 从环境变量 `PROJECT_B_TRACE_API_KEY` 读取。正式工作台使用 `PROJECT_B_TRACE_KEY_REFS` 绑定注册 Agent 与密钥引用。远程上报使用 HTTPS。SDK 直接请求配置的地址。
- 请求体最多 256 KiB，最多 128 条记录。每个 Span 和每个 `end` 分别计一条。单个 Span 最多 64 KiB。`Trace.metadata`、`Span.input`、`Span.output`、`Span.metadata`、`Span.error` 各自最多 12 KiB，以紧凑 UTF-8 JSON 计，单字段 JSON 嵌套最多 12 层（根深度为 0）。重复 JSON 对象键无效。
- 请求包含 `traces` 数组，至少一项。每项是同一 Trace 的增量信封，包含一个或多个 Span、结束标记，或同时包含两者。同一批可含同一 Trace 的多项记录，也可含不同 Trace。

```json
{
  "traces": [
    {
      "schema_version": "1",
      "agent_id": "example-agent",
      "agent_version": "1.0",
      "trace_id": "trace-1",
      "run_id": "run-1",
      "trial_id": "trial-1",
      "metadata": {"suite": "example"},
      "spans": [
        {
          "span_id": "span-1",
          "parent_span_id": null,
          "name": "lookup",
          "type": "retrieval",
          "start_time": "2026-12-06T01:02:03.000Z",
          "end_time": "2026-12-06T01:02:03.040Z",
          "duration_ms": 40,
          "status": "ok",
          "output": ["item-1", "item-2"]
        }
      ]
    }
  ]
}
```

- 标识符为 1–128 个 ASCII 字符，可使用字母、数字及 `_.:~-`。Span 的名称、类型和 Agent 版本为最多 128 字符的非空标签。`type` 可扩展。
- 时间为 UTC RFC 3339，固定毫秒精度与 `Z` 后缀。`duration_ms` 为非负数，SDK 使用单调时钟测量。状态包括 `ok`、`error`、`cancelled`。
- `input`、`output` 可缺省，存在时可用任意合法 JSON 值，包括 `null`。`error` 和 `metadata` 存在时为 JSON 对象。结构由 JSON Schema 定义，大小、父子身份、时间先后与批内记录总数由协议的运行时校验执行。

[请求 JSON Schema](../src/project_b_agent_sdk/schemas/batch-v1.json) · [Trace JSON Schema](../src/project_b_agent_sdk/schemas/trace-v1.json) · [Span JSON Schema](../src/project_b_agent_sdk/schemas/span-v1.json)

## 评测上下文

调度方调用 Agent 业务入口时可传递下列请求头。请求头大小写不敏感，一个字段最多出现一次。Agent 也可以从任务或消息结构中提取同样的三个值，通过 `client.trace_context()` 传入。

| HTTP 请求头 | SDK 参数 | 约定 |
| --- | --- | --- |
| `X-Project-B-Run-Id` | `run_id` | 评测运行 ID，评测必填 |
| `X-Project-B-Trial-Id` | `trial_id` | 单次执行 ID，评测必填 |
| `X-Project-B-Trace-Id` | `trace_id` | 可由调度方预分配，省略时 SDK 生成 |

离线评测必须提供一对 Run/Trial；在线监控可以同时省略或传 `null`。建议调度方为每次 Agent 调用生成独立 Trace ID，并用 Trial ID 关联该次评测执行中的多个调用。每个 `(agent_id, trace_id)` 由一个 SDK 作用域负责结束。

## 分批、幂等和完整性

Collector 以 `(agent_id, trace_id)` 聚合，以 `(agent_id, trace_id, span_id)` 去重。相同 Trace 的版本、关联字段及 Trace metadata 在各批之间保持一致。在线场景省略和显式 `null` 的关联字段等价。字段顺序无关，重复记录内容一致时计为重复；同一标识对应不同内容、Trace 信封字段发生变化或收到超出结束标记声明的 Span 数量时返回 409，整批不写入。

Collector 接收已结束的 Span，无需等父节点或整条 Trace 到达。按 `parent_span_id` 重建关系，`null` 代表根节点。父节点尚未到达时保留其 ID，后续可补齐。SDK 在根函数或显式 Trace 作用域结束时另外发送一条带空 Span 数组的结束记录，增量格式如下。

```json
{
  "schema_version": "1",
  "agent_id": "example-agent",
  "agent_version": "1.0",
  "trace_id": "trace-1",
  "run_id": "run-1",
  "trial_id": "trial-1",
  "metadata": {"suite": "example"},
  "spans": [],
  "end": {
    "status": "ok",
    "end_time": "2026-12-06T01:02:03.040Z",
    "expected_span_count": 1
  }
}
```

`end.status` 表示根函数或显式作用域的执行结果，子节点的错误状态独立保留。`expected_span_count` 包含结束时已开始的全部 Span，包括仍在执行或入队失败的 Span。Collector 仅在已收到 `end`、去重后的 Span 数量符合预期且所有父子路径均可回溯到根时标记完整。缺 Span、缺父节点和父子循环保留为部分 Trace。正式工作台将未结束且结构正常的 Trace 标记为采集中，评测快照等待结束后仍未收到结束标记时转为部分采集。后续数据仍可补齐。

## 响应和重试

成功为 HTTP 200，计数按本次请求计算，幂等重投也可返回成功。SDK 用 HTTP 200 确认该批已接收。

```json
{"accepted_spans":1,"duplicate_spans":0,"accepted_ends":0,"duplicate_ends":0}
```

失败体格式为 `{"error":{"code":"INVALID_REQUEST","message":"Malformed JSON or Trace v1 data."}}`。稳定错误码如下。

| HTTP 状态 | 错误码 | 含义 |
| --- | --- | --- |
| 400 | `INVALID_REQUEST` | JSON、字段、版本或请求长度声明无效 |
| 401 | `UNAUTHORIZED` | 缺少或无效的 API Key |
| 404 | `NOT_FOUND` | 接口或资源不存在 |
| 409 | `TRACE_CONFLICT` | 已存在的记录或信封与本次上传冲突 |
| 413 | `REQUEST_TOO_LARGE` | 请求体超限 |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | 内容类型错误 |
| 429 | `RATE_LIMITED` | Collector 暂时限流 |
| 5xx | `SERVER_ERROR` | Collector 暂时不可用 |

网络错误、请求超时、HTTP 408、429 和 5xx 采用有限次数指数退避。每次重试使用原请求字节及原始 ID。其他状态直接记录失败。SDK 在进程退出前可通过 `close()` 尝试清空有界队列。

## Mock 验证

Mock 监听回环地址，以进程内存保存 Trace，重启后重新开始采集。`GET /health` 检查进程状态，测试专用的 `GET /mock/traces/{agent_id}/{trace_id}` 在鉴权后返回 Span、结束状态、完整性和父子关系。 [本地运行示例](../README.md#安装并运行本地示例)
