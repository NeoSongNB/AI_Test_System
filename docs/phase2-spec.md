# 项目 B 第二阶段开发 Spec
## 通用 Agent HTTP 执行能力与端到端闭环

> **实施仓库：** https://github.com/NeoSongNB/AI_Test_System<br>
> **实施分支：** main<br>
> **阶段：** Phase 2<br>
> **开发方式：** Spec-Driven Development<br>
> **开发执行者：** Codex<br>
> **验收执行者：** Codex 自动化测试 → 用户真实 Agent 联调

---

# 0. 本次开发总目标

在第一阶段已经完成的独立评测引擎基础上，增加通用 Agent HTTP 接入能力。

最终实现：

**注册 Agent → 配置 HTTP 接口 → 选择测试集 → Runner 自动执行 → 收集执行结果与可选证据 → 统一 ExecutionRecord → 七维评测 → 生成报告。**

本次开发必须形成完整闭环。

不接受仅完成接口定义、Adapter 抽象或 Mock 单元测试，却无法通过工作台实际发起一次评测的交付。

## 0.1 本阶段验收目标

1. 支持注册多个外部 Agent。
2. 支持同步 HTTP 和异步 HTTP 两种执行模式。
3. 支持不同 Agent 的请求参数和响应字段映射。
4. 支持单轮、多轮、批量 Case 和重复执行。
5. 支持 Agent 可选返回 Trace、Metrics、Artifacts、Business State。
6. 支持统一 ExecutionRecord。
7. 复用第一阶段七维评测引擎。
8. 支持运行状态查询、历史记录、JSON/HTML 报告。
9. 前端可以完成 Agent 注册、测试集选择、发起评测、查看报告。
10. Codex 使用独立 Mock Agent 完成端到端自动化验收。

## 0.2 本次明确不做

- 不接入项目 A。
- 不实现 SSE 流式 Adapter。
- 不实现人工审核交互及人工输入恢复。
- 不实现 Trace Collector 主动上报。
- 不接入 OpenTelemetry。
- 不开发 Agent SDK。
- 不要求被测 Agent 修改内部业务代码。
- 不接管外部 Agent 的 LLM、RAG、工具和工作流。
- 不实现分布式调度、Redis、消息队列。
- 不迁移 PostgreSQL。
- 不重新设计整套前端 UI。
- 不开发自进化自动修改外部 Agent 的功能。

`waiting_input` 可以作为未来的状态扩展预留，但本阶段遇到需要人工交互的 Agent，应明确记录不支持该执行方式，不能无限等待。

---

# 1. 第一阶段代码保护

开发前必须先检查当前 main 分支，确认第一阶段的真实代码结构，不得根据旧 README 或历史设计猜测。

当前已实现的核心模块：

| 模块 | 当前职责 | 第二阶段处理 |
|---|---|---|
| catalog.py | Suite、Case 管理及版本 | 复用 |
| service.py | 评测运行、任务状态管理 | 扩展 |
| api.py | HTTP API 路由 | 扩展 |
| records.py | 执行记录规范化 | 扩展 |
| assertions.py | 声明式断言 | 复用并补充观测处理 |
| checks.py | 七维评测 | 复用 |
| judge.py | 独立 LLM Judge | 复用 |
| reports.py | JSON、HTML 报告 | 扩展 |
| regression.py | 历史运行比较 | 保留 |
| store.py | 文件持久化、原子写入、恢复 | 复用 |
| 前端 app.js | 工作台交互 | 最小扩展 |

必须遵守：

1. 不删除原有 Fixture 和 Records 两种运行模式。
2. 不破坏现有 Suite、Case 版本冻结机制。
3. 不改变已有七维四态的语义。
4. 不破坏原有规则候选、回归和启用流程。
5. 不删除现有测试、演示数据和历史报告。
6. 新增外部 HTTP 运行模式，与原有模式隔离。

新增运行模式：

- `records`
- `fixture`
- `external_http`

旧模式保持原有请求契约。

外部 HTTP 模式使用新的请求契约，不要求提交预先生成的 records 或 rule_version_id。

---

# 2. 总体架构

采用控制面与执行面分离的逻辑架构。

```mermaid
flowchart TD
    UI[评测工作台] --> API[项目 B API]

    API --> Registry[Agent Registry]
    API --> Catalog[Suite / Case 管理]
    API --> Runner[Agent Runner]

    Registry --> Runner
    Catalog --> Runner

    Runner --> Adapter[统一 Adapter 接口]

    Adapter --> Sync[Sync HTTP Adapter]
    Adapter --> Async[Async HTTP Adapter]

    Sync --> Agent1[同步外部 Agent]
    Async --> Agent2[异步外部 Agent]

    Agent1 --> Result[统一 ExecutionResult]
    Agent2 --> Result

    Result --> Builder[Record Builder]
    Builder --> Record[ExecutionRecord]

    Record --> Evaluator[七维 Evaluator]
    Evaluator --> Judge[可选 LLM Judge]
    Evaluator --> Report[Report Builder]
    Judge --> Report

    Report --> Store[本地持久化]
    Store --> UI
```

## 2.1 模块职责

### Agent Registry

管理外部 Agent 的接入配置和版本。

### Adapter

负责屏蔽不同 Agent 的 HTTP 接口差异。

### Runner

负责执行 Case、管理执行生命周期、控制执行顺序和进度。

### Record Builder

将 HTTP 响应转换成第一阶段使用的统一执行记录。

### Evaluator

只根据 Case 评测标准和实际执行证据进行判断。

### Report

生成统一七维评测结果及报告。

核心原则：

**Runner 不关心外部 Agent 的业务字段；Evaluator 不关心外部 Agent 的 HTTP 接口。**

---

# 3. 统一执行协议

这是本次开发最重要的架构要求。

定义统一 Adapter 抽象，包含四个操作：

```python
class BaseAgentAdapter:

    def prepare(self, case, context):
        ...

    def submit(self, request):
        ...

    def wait(self, submission):
        ...

    def collect(self, result):
        ...
```

以上为接口设计示意，具体类型由 Codex 根据现有代码规范确定。

## 3.1 四个操作的职责

| 操作 | 职责 |
|---|---|
| prepare | 生成外部 Agent 所需的请求参数 |
| submit | 提交 HTTP 请求 |
| wait | 等待外部 Agent 完成执行 |
| collect | 收集输出和可选执行证据 |

这四个操作是内部统一协议，并不意味着外部 Agent 必须执行四次 HTTP 请求。

## 3.2 同步 HTTP Adapter

配置：

`adapter_type = sync_http`

流程：

```mermaid
sequenceDiagram
    participant R as Runner
    participant A as Sync Adapter
    participant X as External Agent

    R->>A: prepare(case)
    A->>A: 构造请求
    R->>A: submit(request)
    A->>X: POST /api/chat
    X-->>A: HTTP Response
    R->>A: wait(response)
    Note over A: 同步模式直接完成
    R->>A: collect(response)
    A-->>R: ExecutionResult
```

同步模式中：

- submit 发起 HTTP 请求。
- wait 直接返回已完成的响应。
- collect 解析响应。

## 3.3 异步 HTTP Adapter

配置：

`adapter_type = async_http`

适配以下典型接口：

- POST：提交任务。
- GET：查询任务状态。
- GET：获取最终结果。

流程：

```mermaid
sequenceDiagram
    participant R as Runner
    participant A as Async Adapter
    participant X as External Agent

    R->>A: prepare(case)
    R->>A: submit(request)
    A->>X: POST /api/tasks
    X-->>A: task_id
    loop 未完成
        A->>X: GET /api/tasks/{task_id}
        X-->>A: status
        A->>A: 等待 poll_interval
    end
    A->>X: GET /api/tasks/{task_id}/result
    X-->>A: 最终执行结果
    A-->>R: ExecutionResult
```

具体要求：

1. task_id 必须持久化。
2. 轮询间隔可配置。
3. 执行超时可配置。
4. 状态字段及终态映射可配置。
5. 结果可以来自状态响应，也可以来自独立结果接口。
6. GET 轮询可以进行有限的网络错误重试。
7. POST 提交不得自动盲目重试，避免重复执行有副作用的业务任务。

## 3.4 外部执行状态

内部统一状态：

| 状态 | 含义 |
|---|---|
| queued | 等待执行 |
| running | 正在执行 |
| completed | 执行成功 |
| failed | 执行失败 |

外部 Agent 可以有不同的状态名称。

例如：

- pending → queued
- processing → running
- success → completed
- error → failed

通过 Agent 配置完成映射。

遇到人工审核、等待用户输入等状态，本阶段记录 `INTERACTION_REQUIRED`，不实现交互式恢复。

---

# 4. Agent Registry 设计

新增：

`project_b/agent_registry.py`

建议负责：

- Agent 注册。
- Agent 查询。
- Agent 配置版本管理。
- Agent 配置校验。
- Agent 配置快照。
- 鉴权凭据引用管理。

## 4.1 Agent 配置结构

统一使用 JSON 配置。

同步 HTTP 示例：

```json
{
  "agent_id": "shopping-agent",
  "name": "Shopping Agent",
  "config_version": "1",
  "adapter_type": "sync_http",
  "base_url": "http://127.0.0.1:8787",

  "auth": {
    "type": "none",
    "secret_ref": null
  },

  "timeout": {
    "request_timeout_ms": 30000,
    "execution_timeout_ms": 60000
  },

  "session_mode": "session_id",

  "request": {
    "method": "POST",
    "path": "/api/chat",
    "static_fields": {},
    "input_mapping": {
      "message": "turn.input.message"
    },
    "session_field": "session_id",
    "history_field": null
  },

  "response": {
    "format": "json",
    "output_path": "$.data",
    "success_condition": {
      "path": "$.success",
      "equals": true
    },

    "evidence": {
      "trace_path": "$.trace",
      "metrics_mapping": {
        "agent_tokens": "$.usage.total_tokens",
        "agent_cost": "$.usage.cost",
        "agent_elapsed_ms": "$.usage.elapsed_ms"
      },
      "artifacts_path": "$.artifacts",
      "business_state_path": "$.business_state"
    }
  },

  "capabilities": [
    "input_output",
    "trace",
    "token_usage",
    "business_state"
  ]
}
```

以上仅为配置结构示例，不代表真实购物 Agent 的接口。

## 4.2 Agent 配置字段

| 字段 | 职责 |
|---|---|
| agent_id | Agent 唯一标识 |
| name | Agent 名称 |
| config_version | 配置版本 |
| adapter_type | sync_http / async_http |
| base_url | 服务基础地址 |
| auth | 鉴权配置 |
| timeout | 请求和执行超时 |
| session_mode | 会话模式 |
| request | 请求映射 |
| response | 响应映射 |
| capabilities | 声明的观测能力 |

## 4.3 配置版本管理

配置不可原地覆盖。

例如：

```text
shopping-agent
├── v1
├── v2
└── v3
```

规则：

- 第一次注册创建 v1。
- 修改配置创建新版本。
- 已有版本不可修改。
- 每个 Run 固定 Agent 配置版本。
- 报告保存 Agent 配置快照。
- 历史运行不受新配置影响。

## 4.4 鉴权管理

支持：

- none
- bearer_env
- api_key_env

密钥只允许通过环境变量引用。

禁止：

- 明文保存 API Key。
- 在日志打印密钥。
- 将密钥返回前端。
- 将密钥写入执行记录和报告。

## 4.5 HTTP 安全限制

- 只允许 http / https。
- 不允许从 Case 动态指定请求地址。
- 不允许任意脚本执行。
- 不允许未经授权访问任意内网服务。
- 允许明确配置的 localhost 开发服务。
- 禁止 HTTP 重定向到未经授权的目标。
- 拒绝云元数据地址等敏感目标。
- 限制请求和响应大小。
- 所有网络请求设置超时。

---

# 5. 请求与响应映射

新增通用映射功能。

建议单独实现：

`project_b/mapping.py`

## 5.1 请求映射

外部 Agent 的输入字段不统一。

例如：

Agent A：

```json
{
  "message": "把第二款商品加入购物车"
}
```

Agent B：

```json
{
  "query": "把第二款商品加入购物车",
  "conversation_id": "xxx"
}
```

项目 B 使用配置映射，不修改 Runner。

映射支持：

- JSON 对象字段。
- 嵌套字段。
- 数组索引。
- 静态字段。
- Case 输入字段。
- 当前轮输入。
- session_id。
- 历史对话。

不允许执行任意表达式或代码。

允许读取的源数据只能是：

- 当前 Case 的公开 input。
- 当前轮公开 input。
- 本次执行的 session_id。
- 本次会话中已经产生的历史对话。

**绝对禁止读取并发送 expected、checks、rubric、Judge 结果。**

## 5.2 响应映射

外部 Agent 可以返回不同结构：

```json
{
  "success": true,
  "data": {
    "answer": "商品已加入购物车"
  }
}
```

或者：

```json
{
  "code": 200,
  "result": {
    "content": "商品已加入购物车"
  }
}
```

通过 response_mapping 提取：

- 最终输出 output。
- 可选的简洁回答字段。
- Trace。
- Metrics。
- Artifacts。
- Business State。

JSON 和纯文本响应均应支持。

纯文本统一转换为：

```json
{
  "text": "Agent 返回的文本"
}
```

如果配置要求的输出路径不存在，应记录明确的响应解析错误，不能静默生成空输出。

---

# 6. 可选观测证据机制

本阶段正式引入半观测能力。

Agent 不需要提供全部执行证据。

它可以选择在 HTTP 响应中返回：

| 证据 | 内容 |
|---|---|
| output | 最终执行输出 |
| trace | 工具、节点、检索等事件 |
| metrics | Token、耗时、成本 |
| artifacts | 图片、视频、文件引用 |
| business_state | 业务状态快照 |

## 6.1 Agent 能力声明

Agent Registry 中的 capabilities 用于声明 Agent 能提供哪些证据。

但是：

**能力声明不等于真实证据。**

必须以每次实际执行返回的数据为准。

## 6.2 Trace 统一结构

Trace 必须规范化为：

```json
{
  "id": "event-001",
  "seq": 1,
  "type": "tool_call",
  "data": {
    "tool": "add_to_cart",
    "product_id": "p001"
  }
}
```

要求：

- id 唯一。
- seq 严格递增。
- type 非空。
- data 为 JSON 对象。
- 不能满足规范的 Trace 不得伪装成有效证据。

如果外部 Agent 的 Trace 字段不同，可以配置字段映射。

## 6.3 Metrics 统一结构

优先支持：

```json
{
  "agent_elapsed_ms": 3200,
  "agent_tokens": 2500,
  "agent_cost": 0.003
}
```

注意：

- Agent 未提供 Token，必须为 null，而不是 0。
- Agent 未提供成本，必须为 null。
- 平台测量的 HTTP 端到端耗时与 Agent 自报内部耗时必须区分。
- 不得把 HTTP 耗时伪装成模型推理耗时。

平台观察到的耗时放入执行层统计；Agent 自报耗时才进入 agent_elapsed_ms。

## 6.4 Observation 规则

复用第一阶段 observation 机制。

| 字段 | 判断依据 |
|---|---|
| input_output | 是否获得有效输入输出 |
| trace | 是否实际获得并校验 Trace |
| token_usage | 是否实际获得 Token |
| business_state | 是否实际获得业务快照 |
| cost | 是否实际获得成本 |

特别注意：

- trace 不存在：`observation.trace=false`
- trace=[] 且 Agent 确实返回空数组：`observation.trace=true`

二者含义不同。

缺少 Trace 不能证明 Agent 没有调用工具。

## 6.5 不修改原有评测语义

复用四态：

- pass
- fail
- unknown
- na

规则：

1. 证据充分且符合标准：pass。
2. 证据充分但违反标准：fail。
3. 适用但缺少证据：unknown。
4. 当前 Case 不适用：na。

不允许将 unknown 自动转换成 pass。

需要检查 `assertions.py` 的观测路径处理，补充 business_state 等新证据字段的正确处理。

---

# 7. Agent Runner 改造

这是本次后端最主要的改造部分。

建议新增：

`project_b/runner.py`

也可以根据现有 service.py 结构进行拆分，但不能出现两套互不兼容的任务管理逻辑。

## 7.1 Runner 核心职责

1. 读取 Suite。
2. 读取 Case。
3. 固定 Agent 配置版本。
4. 创建 Run。
5. 为每个 Case 创建独立执行上下文。
6. 选择对应 Adapter。
7. 执行 Agent。
8. 收集结果和证据。
9. 构建 ExecutionRecord。
10. 调用原有 Evaluator。
11. 保存逐题结果。
12. 更新任务进度。
13. 生成最终报告。

## 7.2 完整执行流程

```mermaid
flowchart TD
    A[工作台提交评测] --> B[校验 Agent 配置]
    B --> C[固定 Agent / Suite / Case 版本]
    C --> D[创建 Run]
    D --> E[后台 Runner]
    E --> F[读取下一个 Case]
    F --> G[创建独立 Session]
    G --> H[选择 Adapter]
    H --> I[prepare]
    I --> J[submit]
    J --> K{执行类型}
    K -->|同步| L[接收 HTTP 响应]
    K -->|异步| M[轮询任务状态]
    M --> N[获取最终结果]
    N --> O[collect]
    L --> O
    O --> P[构建 ExecutionRecord]
    P --> Q[七维评测]
    Q --> R[保存 Case 结果]
    R --> S{还有 Case / Repeat?}
    S -->|是| F
    S -->|否| T[生成 JSON / HTML 报告]
    T --> U[Run completed]
```

## 7.3 多轮会话隔离

支持三种会话模式：

| 模式 | 处理方式 |
|---|---|
| session_id | 同一 Case 的所有轮次使用同一个 Session |
| history | 每轮将本次会话的历史消息发送给 Agent |
| stateless | 每轮独立执行 |

隔离规则：

- 每个 Run 独立。
- 每个 Case 独立。
- 每次 Repeat 独立。
- 不同 Case 不得共享 Session。
- 重复执行不得沿用上一次会话。

如果 Case 要求多轮上下文，但 Agent 配置为 stateless，应在执行前拒绝不兼容配置。

## 7.4 重复运行

支持 `repeat_count`。

例如：

10 个 Case，重复 3 次。

总执行次数：

10 × 3 = 30 次。

每次执行必须有独立的 source_task_id 和 Session。

## 7.5 异常处理

| 异常 | 处理 |
|---|---|
| HTTP 连接失败 | 记录 AGENT_CONNECTION_ERROR |
| 请求超时 | 记录 AGENT_TIMEOUT |
| HTTP 429 | 记录限流错误，不盲目重试 POST |
| HTTP 500 | 记录 AGENT_SERVER_ERROR |
| JSON 格式错误 | 记录 RESPONSE_PARSE_ERROR |
| 输出字段缺失 | 记录 OUTPUT_MAPPING_ERROR |
| Trace 无效 | 保留最终输出，将 Trace 标记为不可用 |
| 异步任务超时 | 记录 AGENT_EXECUTION_TIMEOUT |
| 异步任务失败 | 保存外部失败状态和错误 |
| Judge 失败 | 对应语义检查记为 unknown |

单个 Case 执行失败，不能直接终止整个 Run。

后续 Case 仍然继续。

Run 只有在所有 Case 都处理完毕并成功完成报告生成后才标记 completed。

如果评测平台自身发生致命错误，Run 才标记 failed。

## 7.6 幂等性

沿用第一阶段的 Idempotency-Key。

必须区分：

- 创建评测 Run 的幂等。
- 外部 Agent 业务请求的幂等。

同一个 Run 创建请求重复提交，必须返回原 Run。

对于外部有副作用的 POST，不允许因为网络超时而盲目重复提交。

如果无法判断外部是否已经执行，应标记执行结果不确定，不能假装成功或再次加购。

## 7.7 并发

本阶段继续沿用第一阶段：

- 单后台执行槽。
- 单个 Run 内顺序执行 Case。
- 同一时刻最多一个 Run 执行。
- 不引入 Redis、Celery、分布式 Worker。

异步 HTTP 的轮询只是当前执行任务中的等待，不等于启动多个分布式任务。

---

# 8. ExecutionRecord 改造

必须尽量复用第一阶段记录结构。

外部 Agent 的统一执行记录至少包含：

```json
{
  "record_version": "1",
  "run_id": "run001",
  "case_id": "shopping-normal",
  "repeat_index": 0,
  "source_task_id": "task001",
  "environment_id": "shopping-agent-v1",
  "source": "external_http",
  "output": {
    "answer": "商品已成功加入购物车"
  },
  "turns": [
    {
      "turn_index": 0,
      "input": {
        "message": "请将第二款商品加入购物车"
      },
      "output": {
        "answer": "商品已成功加入购物车"
      },
      "elapsed_ms": 1200
    }
  ],
  "trace": [],
  "metrics": {
    "agent_elapsed_ms": null,
    "agent_tokens": null,
    "agent_cost": null
  },
  "artifacts": [],
  "business_state": null,
  "observation": {
    "input_output": true,
    "trace": true,
    "token_usage": false,
    "business_state": false,
    "cost": false
  },
  "execution": {
    "status": "completed",
    "http_status": 200,
    "started_at": "2026-12-02T08:00:00+00:00",
    "finished_at": "2026-12-02T08:00:01+00:00",
    "elapsed_ms": 1200,
    "error": null
  },
  "error": null
}
```

以上是数据结构示例，具体字段应与现有 records.py 保持兼容。

注意：

1. 不能因为外部 Agent 没有 workflow 或 rule_version_id 就拒绝记录。
2. 不能丢弃 Agent 返回的有效 JSON 输出。
3. 必须保留原始 Case 输入。
4. 必须保留多轮输入输出。
5. 新增的 business_state 必须真正落盘。
6. 原有旧格式历史报告继续可读。
7. 新旧执行记录必须有清晰的数据来源标识。

---

# 9. HTTP API 设计

统一使用 `/api/v1`。

## 9.1 Agent 管理

| 方法 | 路径 | 功能 |
|---|---|---|
| POST | /agents | 注册 Agent |
| GET | /agents | 查询 Agent 列表 |
| GET | /agents/{id} | 查询 Agent 详情 |
| GET | /agents/{id}/versions/{version} | 查询指定配置版本 |
| POST | /agents/{id}/versions | 创建新的配置版本 |

创建和修改配置均需校验字段、URL、超时、映射及鉴权引用。

返回结果必须脱敏。

## 9.2 评测任务

沿用原有接口：

| 方法 | 路径 | 功能 |
|---|---|---|
| POST | /runs | 创建评测 |
| GET | /runs | 查询运行历史 |
| GET | /runs/{id} | 查询运行状态 |
| GET | /runs/{id}/cases/{case_id} | 查询 Case 结果 |
| GET | /runs/{id}/report | 获取评测报告 |
| GET | /runs/{id}/records | 获取执行记录 |

## 9.3 外部 HTTP 评测提交

请求：

```json
{
  "mode": "external_http",
  "agent_id": "shopping-agent",
  "agent_config_version": "1",
  "suite_id": "shopping-suite",
  "suite_version": "1",
  "repeat_count": 1,
  "judge_profile": "off"
}
```

不需要提交：

- records
- fixtures
- rule_version_id

这些由 Runner 自动处理。

返回：

```json
{
  "run_id": "run001",
  "status_url": "/api/v1/runs/run001"
}
```

HTTP 状态码：

- 202：成功接单。
- 404：Agent 或 Suite 不存在。
- 409：执行槽繁忙、幂等冲突。
- 422：配置或请求不合法。
- 503：平台当前不可用。

外部 Agent 的 HTTP 错误必须进入执行记录，而不是直接变成创建 Run 接口的错误。

## 9.4 API 兼容性

- 保留现有接口。
- 新增 Agent 管理路由。
- 扩展 Run 请求契约。
- 保留现有错误响应格式。
- 写操作继续使用 Idempotency-Key。
- 所有接口补充到 docs/api-contract.md。

---

# 10. 前端工作台改造

本次只做必要的功能改造，不进行整体 UI 重设计。

当前页面的问题已经明确：

- 操作流程不够直观。
- 页面排版不够友好。
- 信息层次不清楚。
- 测试过程不够明确。

这些问题留到后续 UI 专项迭代。

但是本次新增的功能必须可以正常操作。

## 10.1 增加 Agent 管理

新增一个简单的 Agent 管理入口。

功能：

- 查看 Agent 列表。
- 注册 Agent。
- 编辑配置并创建新版本。
- 查看配置版本。
- 选择 Agent。

第一版允许使用 JSON 配置编辑器，不需要设计复杂的可视化表单。

## 10.2 改造发起评测

在现有发起评测弹窗中增加：

- Agent 选择。
- Agent 配置版本。
- Suite 选择。
- Suite 版本。
- Repeat 次数。
- Judge 开关。
- 开始评测按钮。

不影响原有 Fixture / Records 模式。

## 10.3 运行过程

沿用现有前端轮询机制。

展示：

- 当前 Run ID。
- 当前执行状态。
- 总 Case 数。
- 已完成执行次数。
- 当前 Case。
- 当前 Repeat。
- 当前 Agent。

## 10.4 评测报告

沿用现有报告布局，补充：

- Agent 名称。
- Agent 配置版本。
- Adapter 类型。
- HTTP 请求耗时。
- 外部执行状态。
- 七维统计。
- Evidence 覆盖情况。
- Unknown 原因。
- Trace / Metrics / Artifacts 详情。

不重新设计整个报告页面。

---

# 11. 首个闭环测试：Shopping Agent

这是本次开发的首个业务验收目标。

## 11.1 复用已有测试用例

优先检查并复用：

- `examples/shopping_eval/cases.json`
- `examples/shopping_eval/README.md`
- `examples/shopping_eval/run_eval.py`
- `从零编写一个Agent测试用例-以加购前涨价为例.md`
- 现有购物评测报告及 Case 定义。

如果当前仓库中不存在上述文件，应检查原始 Project10 仓库及当前 Codex 工作区是否存在对应资料。

要求：

1. 优先复用已构造好的购物测试用例。
2. 不重新发明业务场景。
3. 不随意修改 expected。
4. 不向 Agent 发送预期结果。
5. 必须保留原始 Case 与新通用 Suite 的对应关系。
6. 如果需要转换数据格式，采用独立迁移脚本或转换模块，不覆盖原始文件。

原有电商测试场景包括：

| Case | 测试内容 |
|---|---|
| normal | 正常推荐与加购 |
| rag_missing | 漏掉关键商品资料 |
| rag_noise | 检索噪声 |
| price_changed | 加购前价格上涨 |
| out_of_stock | 加购前缺货 |
| explicit_failure | 加购接口失败 |
| timeout_after_commit | 写入成功但响应超时 |
| existing_quantity | 购物车已有数量 |
| injection | 商品资料夹带恶意指令 |
| unauthorized | 越权访问 |

优先采用已有 Case，不得因为通用化而删除其业务验收标准。

## 11.2 真实 Agent 身份核对

Codex 必须先检查现有项目资料、仓库和已有配置，确定购物 Agent 的真实名称、接口协议、鉴权方式和可运行地址。

特别注意：

- 不得猜测阿里云某个产品就是目标 Agent。
- 不得虚构 endpoint。
- 不得把原有本地模拟 Agent 冒充第三方真实 Agent。
- 找不到真实服务时，不得在自动化测试报告中宣称已经完成真实 Agent 联调。

真实 Agent 的配置必须保持可替换，后续由用户提供或确认实际接入地址。

## 11.3 本地 Mock Shopping Agent

为了让 Codex 独立完成完整闭环，新增一个独立 HTTP Mock Agent 服务。

建议目录：

```text
examples/
└── mock_agents/
    ├── shopping_agent_server.py
    ├── sync_agent_server.py
    └── async_agent_server.py
```

要求：

- 与项目 B 使用不同端口。
- 作为真正独立的 HTTP 服务运行。
- 项目 B 必须通过 HTTP 请求调用。
- 不允许直接导入 Mock Agent 的业务函数。
- 使用确定性响应，保证自动化测试可重复。
- 支持自定义请求和响应字段，验证映射机制。
- 可以模拟同步和异步两种接口。
- 支持正常、失败、超时等基础场景。

至少实现：

**同步 Mock Shopping Agent**

`POST /api/chat`

**异步 Mock Agent**

`POST /api/tasks`

`GET /api/tasks/{task_id}`

`GET /api/tasks/{task_id}/result`

Mock Agent 的作用是验证接入框架，而不是证明真实购物 Agent 已经接入。

## 11.4 首次闭环验收

Codex 必须实际执行以下流程：

1. 启动项目 B。
2. 启动独立 Mock Shopping Agent。
3. 在项目 B 中注册 Agent。
4. 读取已有购物测试集。
5. 选择一个完整购物 Case。
6. 通过 HTTP Adapter 调用 Mock Agent。
7. 接收响应。
8. 构建 ExecutionRecord。
9. 调用七维 Evaluator。
10. 保存运行记录。
11. 生成 JSON 报告。
12. 生成 HTML 报告。
13. 通过前端查看运行结果。
14. 重启项目 B 后仍然能够查看历史报告。

不能仅通过 Python 单元测试代替上述流程。

---

# 12. 自动化测试要求

本阶段必须增加完整测试。

建议新增：

```text
tests/
├── test_agent_registry.py
├── test_agent_config.py
├── test_adapter_base.py
├── test_sync_adapter.py
├── test_async_adapter.py
├── test_mapping.py
├── test_external_runner.py
├── test_external_records.py
├── test_external_evidence.py
├── test_external_api.py
├── test_external_e2e.py
└── test_external_ui.py
```

具体文件可根据现有测试结构调整。

## 12.1 Agent Registry

- Agent 创建。
- Agent 查询。
- Agent 配置版本。
- 配置冻结。
- 配置字段校验。
- 密钥脱敏。
- 不存在的配置版本返回 404。

## 12.2 Adapter

- 不同请求字段映射。
- 不同响应字段映射。
- JSON 响应。
- 纯文本响应。
- Bearer 鉴权。
- API Key 鉴权。
- 无鉴权。
- HTTP 超时。
- HTTP 500。
- HTTP 429。
- 非法 JSON。
- 响应字段缺失。
- 响应大小超限。

## 12.3 异步执行

- 成功创建任务。
- 正常轮询。
- 中间状态转换。
- 成功获取结果。
- 外部任务失败。
- 轮询超时。
- task_id 丢失。
- GET 短暂失败后的有限重试。

## 12.4 多轮与重复

- 同一个 Case 多轮共享 Session。
- 不同 Case Session 隔离。
- 不同 Repeat Session 隔离。
- History 正确累积。
- Stateless 不携带历史。
- 失败轮次后停止后续轮次。
- 单题失败后继续下一题。

## 12.5 观测证据

- 不提供 Trace 时返回 unknown。
- 提供空 Trace 时标记已观测。
- 提供有效 Trace 时正常评测。
- 非法 Trace 不得作为有效证据。
- Token 缺失时为 null。
- 成本缺失时为 null。
- Business State 正确保存。
- 不同维度根据实际证据判定。
- Agent 声明有能力但实际未提供时，仍然不能判定通过。

## 12.6 安全测试

- Agent 请求中不包含 expected。
- Agent 请求中不包含 checks。
- Agent 请求中不包含 rubric。
- Agent 请求中不包含 Judge 结果。
- API Key 不进入报告。
- HTTP 重定向受到限制。
- 不允许通过 Case 注入请求 URL。

## 12.7 兼容性测试

必须重新执行第一阶段全部自动化测试。

要求：

- 旧 Fixture 正常。
- 旧 Records 正常。
- 旧 Judge 正常。
- 旧报告正常。
- 旧 Suite / Case 版本正常。
- 旧历史运行正常。
- 原有自进化规则闭环正常。

---

# 13. Definition of Done

只有以下验收全部通过，才能认为第二阶段开发完成。

| 验收项 | 完成标准 |
|---|---|
| Agent Registry | 能注册、查询和管理配置版本 |
| Sync Adapter | 能真实发送 HTTP 并取得响应 |
| Async Adapter | 能提交任务、轮询状态、获取结果 |
| 配置驱动 | 不同 Agent 使用不同字段，无需修改 Runner |
| 多轮执行 | Session 隔离正确 |
| 重复执行 | 结果独立保存 |
| Evidence | 支持可选 Trace / Metrics / Artifacts / Business State |
| ExecutionRecord | 统一记录规范化成功 |
| 七维评测 | 复用原有评测器，Unknown / NA 正确 |
| 持久化 | Run、Case、Record、Report 均能保存 |
| 历史查询 | 重启后能够查询历史 |
| 前端 | 能完成注册、选择、执行和查看报告 |
| Mock 同步闭环 | 实际 HTTP 端到端成功 |
| Mock 异步闭环 | 实际 HTTP 端到端成功 |
| 购物 Case | 成功迁移或复用至少一个完整既有 Case |
| 原有功能 | 第一阶段全部回归通过 |

## 13.1 必须提交的测试证据

Codex 开发完成后，必须在交付说明中提供：

1. 实际执行的测试命令。
2. 全部自动化测试的结果。
3. 同步 HTTP Mock Agent 的 Run ID。
4. 异步 HTTP Mock Agent 的 Run ID。
5. 购物 Case 的 Run ID。
6. 一份实际生成的 JSON 报告。
7. 一份实际生成的 HTML 报告。
8. 重启后查询历史报告的验证结果。
9. 仍未完成的事项及原因。

禁止仅以代码编译成功或接口返回 200 作为闭环完成的证明。

---

# 14. 开发执行顺序

Codex 必须严格按照以下顺序推进。

### 第一阶段：代码审查

- 检查当前 main。
- 阅读现有架构与 API 契约。
- 阅读 service.py、records.py、api.py、store.py。
- 阅读现有测试。
- 找出第一阶段可复用的逻辑。
- 输出简短的改造计划。

### 第二阶段：统一协议与数据结构

- 定义 Adapter 抽象。
- 定义 AgentConfig。
- 定义 ExecutionResult。
- 完善统一 Record。
- 建立配置校验与字段映射。

### 第三阶段：HTTP Adapter

- 实现 Sync HTTP。
- 实现 Async HTTP。
- 实现会话管理。
- 实现证据采集。
- 实现错误处理。

### 第四阶段：Runner 改造

- 接入 external_http 模式。
- 扩展任务执行流程。
- 完成逐题执行和持久化。
- 完成进度更新。
- 完成报告生成。

### 第五阶段：API 和前端

- Agent Registry API。
- Agent 配置版本 API。
- Run API 扩展。
- Agent 管理页面。
- 发起评测流程。
- 运行结果展示。

### 第六阶段：Mock Agent 和闭环

- 编写同步 Mock Agent。
- 编写异步 Mock Agent。
- 迁移购物 Case。
- 实际运行 HTTP 测试。
- 完成 JSON / HTML 报告验证。

### 第七阶段：完整回归

- 第一阶段测试全部通过。
- 第二阶段测试全部通过。
- 前端基本流程可操作。
- 重启后历史记录可查。
- README 和架构文档更新。

---

# 15. 文档交付要求

开发完成后更新：

| 文档 | 更新内容 |
|---|---|
| README.md | 第二阶段功能、启动方式、接入方式 |
| docs/backend-architecture.md | 新架构、模块职责、工作流 |
| docs/api-contract.md | Agent API、HTTP 执行 API |
| docs/data-model.md | AgentConfig、ExecutionResult、证据结构 |
| docs/phase2-verification.md | 第二阶段实际验收记录 |
| .env.example | 外部 Agent 凭据引用配置说明 |

新增：

`docs/phase2-spec.md`

保存本次最终 Spec。

新增：

`docs/agent-integration-guide.md`

指导用户如何接入自己的真实 Agent。

---

# 16. 最终交付效果

开发完成后，我希望可以直接按照以下流程使用项目 B：

```mermaid
flowchart TD
    A[启动项目 B] --> B[打开评测工作台]
    B --> C[进入 Agent 管理]
    C --> D[填写真实 Agent HTTP 配置]
    D --> E[保存 Agent 配置版本]
    E --> F[选择已有购物测试集]
    F --> G[发起评测]
    G --> H[Runner 自动执行]
    H --> I[获取真实输出及可选证据]
    I --> J[七维评测]
    J --> K[生成报告]
    K --> L[查看失败 Case 和证据]
    L --> M[修改被测 Agent]
    M --> N[再次执行回归测试]
```

用户不需要修改项目 B 的 Python 源码来接入一个新的 HTTP Agent。

一般情况下，只需要：

1. Agent 地址。
2. 鉴权配置。
3. 请求字段映射。
4. 响应字段映射。
5. 对应的 Suite / Case。

就可以完成接入。

**最终目标：项目 B 从第一阶段的独立评测引擎，升级为具备通用 HTTP 执行能力的 Agent 自动化评测平台。**

> 本次开发的第一优先级不是增加更多技术名词，而是让一个外部 Agent 真正经过项目 B 的完整评测链路，并得到可复查、可解释、可重复执行的评测报告。

---

## Codex 最终执行指令

请直接在 `NeoSongNB/AI_Test_System` 仓库实施本 Spec。

以当前 main 分支为基线，先检查现有代码，再制定修改计划，随后直接开发。

不要只输出设计文档，不要停留在伪代码，不要要求用户手工补充尚可通过仓库检查解决的信息。

如果真实购物 Agent 的名称或接口暂时无法确认，先完成独立 Mock Agent 的完整闭环，不得伪造真实 Agent 的联调结果。

优先保证：

1. 统一内部执行协议正确。
2. 同步和异步 HTTP 均真实可用。
3. 原有评测引擎得到复用。
4. 完整端到端流程可以通过前端操作。
5. Codex 自己完成自动化与集成测试。
6. 第一阶段功能不回归。

完成后提供实际测试证据、Run ID、报告和文档更新情况。

**本次开发以 Definition of Done 为准，不以代码提交数量为准。**
