# 接入外部 HTTP Agent

确认 Agent 的地址、鉴权、提交请求和响应字段。异步服务还需要提供任务 ID、状态接口和外部状态值。首次接入可选用测试环境，确认任务提交产生的业务写入符合预期。

## 注册同步 Agent

把配置粘贴到工作台的「Agent 管理 → 注册 Agent」。以下地址和字段对应本仓库的独立购物 Mock。要接入自己的 Agent，请使用它实际开放的接口协议。

```json
{
  "agent_id": "my-agent",
  "name": "我的 Agent",
  "adapter_type": "sync_http",
  "base_url": "http://127.0.0.1:8787",
  "session_mode": "session_id",
  "auth": { "type": "none" },
  "timeout": { "request_timeout_ms": 30000, "execution_timeout_ms": 60000 },
  "request": {
    "path": "/api/chat",
    "input_mapping": { "query": "turn.input" },
    "session_field": "conversation"
  },
  "response": {
    "output_path": "$.payload.value",
    "answer_path": "$.payload.value.message",
    "success_condition": { "path": "$.ok", "equals": true },
    "evidence": {
      "trace_path": "$.events",
      "trace_mapping": { "id": "event_id", "seq": "order", "type": "kind", "data": "details" },
      "metrics_mapping": { "agent_elapsed_ms": "$.usage.elapsed" },
      "artifacts_path": "$.attachments",
      "business_state_path": "$.snapshot"
    }
  }
}
```

- `base_url` 填写 HTTP(S) origin，可含端口。业务路径填在 `request.path`。提交使用 POST。固定参数放入 `static_fields`。
- 请求映射的键是目标路径，支持 `payload.items[0].query`。值可引用 `case.input`、`turn.input`、`session_id` 或 `history`，例如 `turn.input.message`。Case 的标准与裁判信息保存在项目 B。请求体上限 256 KiB，响应上限 512 KiB，JSON 映射支持最多 64 层嵌套。
- `session_id` 模式通过 `session_field` 发送本次独立会话 ID。也可通过 `input_mapping` 显式映射它。`history` 模式通过 `history_field` 或映射发送此前轮次的角色与内容。`stateless` 模式适用于独立单轮问题。
- JSON 可选 `output_path` 和 `answer_path`。省略输出路径时保存完整 JSON。若响应是 UTF-8 文本，设置 `"response": {"format": "text"}`，记录中的路径为 `output.text`。
- `response.evidence` 中的字段均可省略。Trace 统一为 `id`、`seq`、`type`、`data`，字段不同可用 `trace_mapping`。Metrics 支持 `agent_elapsed_ms`、`agent_tokens` 和 `agent_cost`。产物使用 `id`、`kind`、`ref` 和 `version`。业务快照可经 `business_state` 断言。证据不足的适用检查显示 unknown。

## 注册异步 Agent

使用 `adapter_type: async_http`，将 `request.path` 改为任务提交接口，并加入 `async` 配置。

```json
{
  "task_id_path": "$.task.key",
  "status_path": "/api/tasks/{task_id}",
  "status_field": "$.phase",
  "status_mapping": {
    "pending": "queued",
    "processing": "running",
    "success": "completed",
    "error": "failed",
    "input": "waiting_input"
  },
  "result_path": "/api/tasks/{task_id}/result",
  "error_path": "$.reason",
  "poll_interval_ms": 1000,
  "get_retries": 1
}
```

任务 ID 在第一次轮询前保存。支持整数或最多 256 字符的路径段标识，可使用字母、数字和 `_.~-`。省略 `result_path` 时，直接使用成功状态的 JSON 响应提取输出。独立结果接口可返回 JSON 或文本。需要人工输入时，该次执行记录 `INTERACTION_REQUIRED`。超时和网络错误都保存在执行详情中，POST 的结果不明确时可看到 `outcome_uncertain`，异步 GET 的网络重试次数为 0 至 3。

`request_timeout_ms` 范围为 10 至 120000，`execution_timeout_ms` 范围为 10 至 600000，覆盖整个 Case 的轮次和轮询。轮询间隔范围为 10 至 60000 毫秒。

## 鉴权与地址

Bearer 认证使用 `{"type":"bearer_env","secret_ref":"PROJECT_B_AGENT_SECRET_SHOPPING"}`。API Key 认证使用 `{"type":"api_key_env","secret_ref":"PROJECT_B_AGENT_SECRET_SHOPPING","header":"X-API-Key"}`。凭据值写入本机忽略的 `.env` 或运行进程的环境变量，重新启动工作台后读取。

回环开发地址可以直接配置。授权的私网服务应在后端进程配置 `PROJECT_B_AGENT_ALLOWED_ORIGINS`，使用逗号分隔的完整 origin，包含实际端口。运行时检查所有 DNS 解析结果并连接已验证地址。禁用重定向及环境代理，拒绝元数据和链路本地地址。

## 运行、查看与修订

1. 导入套题，或在「测试集管理」创建 Case 和 Suite 版本。
2. 打开「开始评测」，选择「外部 Agent HTTP」，并选定 Agent 配置版本、Suite 版本和重复次数。
3. Judge 默认关闭。需要语义评分时再启用本机已配置的 Judge。
4. 运行时查看当前用例、重复索引和完成次数。完成后打开七维结果，以及 Trace、Metrics、产物、业务快照和分轮记录。
5. 从报告工具下载 JSON 或打开 HTML。纠正 Agent 后再次执行，通过「历史对比」查看可比运行差异。配置修改保存为新版本，历史快照保留原运行所用信息。

购物演示复用 Project 10 的 `shopping_001` 至 `shopping_006`，保持原题 ID、输入及 expected。转换后的断言基于原题的最终状态、商品、数量、写入前置条件及工具记录。真实服务需要提供与该 Suite 对应的测试环境和观测证据。 [原始购物评测说明](https://github.com/NeoSongNB/AI_Test_System/tree/df6f63e/examples/shopping_eval) · [第二阶段验收记录](phase2-verification.md)


## 使用正式 Trace Collector

将上报地址设为评测工作台的 `POST /api/v1/traces`。平台侧以 `PROJECT_B_TRACE_KEY_REFS` 指定 Agent ID 到专用密钥环境变量名的映射。SDK 使用与工作台注册时一致的 `agent_id`。在 Agent 业务入口调用 `client.trace_context_from_headers(request.headers)`。异步任务应在提交阶段保存原始关联头，并在 worker 的埋点入口绑定头部作用域。

工作台在一次 Trial 中为不同调用轮次生成独立的 Trace ID。保留业务响应里的结果及已有证据映射；SDK 后台上报独立于业务响应。接受联调后，可在 Trace 中心筛选 Agent 与 Trial，并在报告中定位 Rubric 使用的快照和 Span。 [配置与本地示例](../sdk/python/README.md#连接正式工作台)

## 让编程 Agent 自动协助接入（Skill）

将仓库中的 [project-b-agent-integration](../skills/project-b-agent-integration/SKILL.md) Skill 放入目标 Agent 项目的编程助手技能目录（按该助手支持的 Skill 安装方式），让其遵循已有业务入口、HTTP 注册、Python SDK 埋点、线上/线下来源区分及证据验证流程。编程助手可以根据真实代码生成不含密钥的注册配置，但实际地址、模型与数据授权仍由用户确认。

如果暂时没有可用的业务 Agent，可使用 [模型驱动只读 FAQ 参考 Agent](../examples/external_agents/README.md)。它依赖用户提供已部署、已授权的 Chat Completions 端点，不使用预置模拟回复；本地自动化只验证协议和 SDK，不代表真实模型或生产 Agent 已联调。
