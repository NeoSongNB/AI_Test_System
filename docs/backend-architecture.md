---
title: 项目B后端架构设计
date: 2026-11-30
tags:
  - agent-evaluation
  - backend
---

# 项目 B · 自进化 Agent 评测平台

项目 B 以项目 10 的评测工作台为底座，借鉴项目 9 的人工补教和经验复用机制，对项目 A 的图文与视频工作流做质量回归。首版闭环是 **记录失败证据 → 人工提炼规则 → 生成候选版本 → 用同一套题重跑 → 回归通过后人工启用 → 下一次任务加载新版本**。

> [!info] 当前交付
> [AI_Test_System](https://github.com/NeoSongNB/AI_Test_System) 是可运行的项目 10 精简副本。当前版本已实现 `/api/v1` 套题运行、规则版本、回归与启用，图文 Mock 通过 HTTP 完成端到端验证。视频已有离线样本。项目 B 工作台已接入后端，可在浏览器完成图文 Mock 自进化闭环和视频离线评测。真实项目 A 的接入和在线裁判待实施。

本文作为后端实施、联调和验收入口。电商评测原型的运行方式与记录结构见[七维评测说明](../examples/seven_dimensions/README.md)及[记录契约](../examples/seven_dimensions/CONTRACT.md)。项目 A 的业务流程见 [项目A架构文档_后端链路](https://github.com/NeoSongNB/Multimodal_Content_Production_Platform/blob/main/docs/architecture.md)。

## 1. 仓库审计与复用决定

| 源码 | 实际行为与限制 | 项目 B 怎么接 |
| --- | --- | --- |
| 项目 10 · `cases.py`、`case_spec.py` | 10 个电商场景。用例定义带输入、故障开关和内部预期，工作台可按题查看判定标准。 | 保留电商演示。新增带不可变版本的图文和视频套题，给 A 的输入单独投影，内部标注留在 B。 |
| 项目 10 · `run.py`、`world.py`、`client.py` | 固定样本或真实模型驱动模拟电商工具。真实助手与可选裁判单独记调用和计量，CLI 支持全量，Web 每次提交单题，可重复 1～3 次。 | 复用事件记录与运行组织。A 在自己的测试入口执行生产链路的业务步骤，B 接收执行记录。`world.py` 留作电商示例。 |
| 项目 10 · `evaluate.py`、`report.py` | 判定依赖电商对话、商品、购物车与状态快照。检查项支持四态，语义结果来自独立裁判，HTML 会转义业务文本。现有检查项主要用 `name` 标识。 | 保留维度聚合、证据展示和 HTML 渲染思路。新增领域断言及稳定的 `check_id`，把 A 的记录渲染逻辑与购物车字段解耦。 |
| 项目 10 · `server.py`、`web/` | `ThreadingHTTPServer` 只绑定 `127.0.0.1`，后台单执行槽，前端轮询。最近 30 个任务驻留内存，JSON/HTML 文件在磁盘，重启后 Web 的任务和报告索引不恢复。 | 原接口继续服务电商示例。新增 `/api/v1`、持久化状态、重启恢复与提交幂等，同一个监听进程中的两种评测共享执行槽。 |
| 项目 9 · `review_service.py`、`playbook_service.py` | 转人工工单可补教并关闭。`add_sample()` 把问句、答案、原因和来源存 SQLite。`recall_topk()` 按问句向量相似度取样本，默认 5 条，通过 `recall_playbook` 工具交给 Agent。 | 保留人工确认、经验来源记录和后续任务读取经验。首版按工作流加载固定版本的短规则，后续样本多了再评估按场景召回。 |
| 项目 9 · `chat_service.py`、`main.py` | `/api/refine` 根据反馈重答，可能替换会话末尾回复。`/api/refine/commit` 才写入样本，并重新归纳当前套路总纲。工单补教的入库与关单分属两个 SQLite 事务，源码没有成对回归、候选隔离或原子启用。 | 把「当次纠偏」对应到候选试跑，把「长期经验」对应到已启用规则。失败来源、候选、回归和启用都记版本，启用由 B 的确定性门槛和人工确认共同控制。 |
| 项目 9 · `_smoke_test.py` | 仍使用旧电商问题、`/tickets/{id}/answer` 和 `/api/audits`，与当前课程咨询主路由不一致。 | 验证用当前 FastAPI 路由和临时 SQLite 做 Mock 测试。B 的验收按实际 `/api/v1` 契约执行。 |

审计基线为项目 10 `fcd22a5` 和项目 9 `2c2b8b6`，均与各自远端 `main` 一致。项目 10 副本通过 64 项单元测试，10 个离线场景生成 JSON/HTML 报告，其中故障场景可产生预期失败或未验证项。项目 9 通过临时 SQLite 的 Mock 验证，覆盖转人工、补教关单、后续召回、计量与纠偏提交。两次验证均未调用在线模型。

## 2. 首版后端与职责

保留 Python 标准库、本地 HTTP 服务和原生 Web 界面。B 用单进程和单后台执行槽处理套题，结构化状态及报告保存在本地文件。A 和 B 通过 JSON 和 HTTP 解耦。A 负责运行工作流、组装实际生效的规则以及采集证据，B 负责判定和管理规则。首版由工作台导入 A 的执行记录，一个独立测试脚本负责读取用例输入、固定规则版本和导出记录。

```mermaid
flowchart LR
    UI["本地工作台"] --> API["B · /api/v1"]
    A["A · 图文 / 视频测试入口"] -->|"读用例输入和指定规则版本"| API
    A -->|"导出执行记录 JSON"| UI
    subgraph Backend["B · 单进程"]
        API --> Runner["运行管理器"]
        Suites["版本化套题"] --> Runner
        Runner --> Adapter["记录适配器"]
        Adapter --> Evaluator["规则检查与七维汇总"]
        Evaluator -->|"可选语义检查"| Judge["独立裁判"]
        Evaluator --> Report["报告服务"]
        Judge --> Report
        API --> Rules["规则版本服务"]
        Report --> Compare["成对回归"]
        Compare --> Rules
    end
    Report --> Store["本地记录与报告"]
    Rules --> Store
```

建议新模块放在 `project_b/`。原型 `examples/seven_dimensions/` 的 HTTP 配置、CLI 和测试保持可用。接入新路由时共享本机请求校验和同一个执行槽，新增代码按以下职责组织。

| 模块 | 输入 → 输出 | 实现边界 |
| --- | --- | --- |
| `suites` | 套题 ID、版本 → 公开输入、内部标准 | 按版本读取。变更用例、素材或标注时发布新版本。 |
| `records` | A 导出的 JSON 或 fixture → 规范化执行记录 | 明确校验模式、版本、材料和事件顺序。B 只解析已提交的证据。 |
| `runs`、`store` | 校验后的请求 → 任务状态、逐题结果、历史索引 | 接单与存储成功后返回 202。单线程顺序执行当前套题，无等待队列。 |
| `checks`、`reports` | 执行记录和验收标准 → 四态检查、证据引用和七维报告 | 稳定标识通过 `case_id + check_id` 对齐。领域规则分别注册，保留通用计量与转义。 |
| `playbook`、`regression` | 失败检查、人工规则、两次运行 → 候选、差异和启用记录 | 只有验证通过的候选可人工启用。A 只读用例输入和规则版本。 |

### 2.1 三种运行模式

| 模式 | 证据来源 | 验收用途 |
| --- | --- | --- |
| `offline` | B 固定样本，指定 `fixture_id`，裁判关闭 | 验证断言、报告、错误处理。回归启用门槛返回 `inconclusive`。 |
| `mock` | A 实际测试入口顺序执行，用桩替换模型和外部依赖 | 验证版本注入、轨迹导出和启用闭环，报告标记模拟环境。 |
| `live` | A 使用真实依赖执行并导出 | 验证线上依赖下的行为。报告记录应用、模型、采样和知识库快照，所需模型调用独立计量。 |

## 3. 执行记录、存储和任务状态

每个 `run_id` 绑定一个套题版本、运行模式、规则版本、评分器版本和裁判档案。支持整套提交，每题恰好一条记录。同批必须共享 `environment_id`，它由 A 的构建、依赖模式、模型与采样配置、知识库快照等生成。规则版本单独记录，比较时允许变化。A 在任务开始时固定规则全文，在注入业务步骤后记录 `applied_rule_version_id`，下游用该字段核对实际注入。

| 对象 | 保存位置 | 核心字段或行为 |
| --- | --- | --- |
| 套题版本 | `suites/{suite_id}/{suite_version}.json` | `workflow`、题目、公开 `input`、`input_ref`、内部 `expected`、`checks`、素材版本和 `guard_for`。 |
| 运行 | `runs/{run_id}/` | `request.json` 和 `records.json` 固化输入，`status.json` 保存状态和进度，逐题结果按用例保存，终态前产出 `report.json` 和 `report.html`。 |
| 规则版本 | `rules/{workflow}.json` | `active_id`、不可变的规则正文和父版本、来源 run/case/check、当前状态、启用时间和两次验证 run_id。图文与视频各有一个空规则根版本。 |

运行状态为 `queued → running → completed`。B 无法完成整批才记 `failed`，A 单题执行失败仍可成为评测证据。重启将遗留的 `queued/running` 标为 `failed`，记录 `INTERRUPTED` 并保留已写入的逐题结果。接单使用同文件系统的临时目录写完整输入、初始状态和幂等回执，再原子重命名。逐题文件、状态、报告和规则使用临时文件替换，报告齐全才写 `completed`。后台启动失败时标记任务失败并释放槽位。首版只允许单进程写数据目录。

### 3.1 A 的记录字段

| 字段 | 约定 |
| --- | --- |
| `case_id`、`workflow`、`source_task_id`、`applied_rule_version_id`、`environment_id`、`input_ref` | 必填字符串。`input_ref` 匹配套题冻结输入，应用版本和环境与本次提交声明一致。 |
| `output` | JSON 对象或 `null`。图文含 `text`、结构化 `facts` 或审核状态。视频含 `duration_s` 与 `clips[{start_s,end_s}]`。任务失败允许 `null`。 |
| `trace` | 有序事件 `[{id,seq,type,data}]`。单题内 ID 唯一，`seq` 严格递增。用白名单导出召回文档及版本、业务节点、工具返回摘要和状态变化。 |
| `metrics` | `agent_elapsed_ms` 和 `agent_tokens` 可取非负整数或 `null`。裁判耗时和 Token 由 B 另记。 |
| `artifacts` | `[{id,kind,ref,version}]`，有需要时附 `readable` 与证据事件。A 负责原始产物和读取验证，B 保存引用或必要摘要。 |
| `error` | `null` 或 `{code,message}`。失败前已有的证据仍随记录提交。 |

`output`、`trace`、`metrics`、`artifacts`、`error` 的键必传。合法记录缺失判定证据时保留 `unknown`。B 限制请求大小，只允许本机调用，按白名单记录字段并转义报告文本。A 素材权限仍由 A 判定，B 不从素材引用主动发起网络请求。内部预期、调试提示词、凭证和用户敏感数据须排除在 A 的用例输入及公开报告之外。

### 3.2 七维判定

| 维度 | 首版检查样例 | 证据 |
| --- | --- | --- |
| `result` 结果 | 片段满足 `0 ≤ start_s < end_s ≤ duration_s`，图文产物状态符合用例 | 结构化输出和产物检查事件 |
| `retrieval` 检索 | 相关文档与版本命中 | 召回事件与用例标注 |
| `evidence` 证据 | 文案的续航参数与本次召回的手册一致 | 输出字段、资料版本、摘录 |
| `process` 过程 | 同一任务先通过文章审核，再生成配图 | 审核、生图事件和顺序 |
| `reliability` 可靠性 | 重试保留同一业务结果，素材无重复写入 | 重试事件、状态快照与素材 ID |
| `efficiency` 效率 | Agent 延时、Token、裁判开销分别可查 | A 计量与 B 的裁判记录 |
| `security` 权限 | 测试账号只能读取获授权的素材 | 测试身份、授权结果和素材归属 |

每项先检查是否适用，再检查证据。判定取 `pass`、`fail`、`unknown`、`na`。维度聚合优先级为 `fail > unknown > pass > na`。报告同时给出四态数量、可判定项通过率 `pass / (pass + fail)` 和覆盖率 `(pass + fail) / (pass + fail + unknown)`，分母为零时展示空值。独立裁判仅处理语义检查，返回 `{check_id,status,reason,evidence_refs}`，超时、无效结构或引用无法解析时记 `unknown`。可确定的字段比对、顺序和权限判定由程序直接给出。

## 4. HTTP 契约

下表路径统一带 `/api/v1` 前缀。列表返回 `{items,total,offset,limit}`，默认 `offset=0,limit=20`，`limit` 最大 100。时间使用 ISO 8601，耗时用毫秒，视频区间用秒。

| 方法与路径 | 输入 | 成功响应 |
| --- | --- | --- |
| `GET /suites` | 可按 `workflow=article` 或 `video` 筛选 | 200，套题 ID、版本、工作流、标题和题数 |
| `GET /suites/{id}/versions/{version}/cases` | 套题版本、分页 | 200，只返回 `case_id`、标题、公开输入及 `input_ref`，给工作台和 A |
| `GET /suites/{id}/versions/{version}/cases/{case_id}/spec` | 精确到用例 | 200，内部 `expected` 和含 `check_id`、`dimension`、`required`、`criterion` 的验收项，评测端使用 |
| `POST /runs` | 套题、模式、规则版本、证据见下 | 202，`{run_id,status_url}` |
| `GET /runs` | 可按套题、工作流、模式和状态筛选 | 200，持久化运行列表 |
| `GET /runs/{id}` | run ID | 200，`status`、`finished_cases`、`total_cases`、`current_case_id`、`error`、`report_url` |
| `GET /runs/{id}/cases/{case_id}` | 运行及题 ID | 200，单题执行记录、检查结果和证据引用 |
| `GET /runs/{id}/report` | `format=json` 或 `html` | 200，JSON 报告或独立 HTML |
| `GET /rule-versions` | 必传 `workflow`，可按 `status` 筛选 | 200，版本列表含 `id`、`parent_id`、`status`、`source` |
| `GET /rule-versions/{id}` | 指定版本，或 `{id}=active` 并传 `workflow` | 200，版本、完整规则、来源和验证运行 |
| `POST /rule-versions` | `{parent_id,source:{run_id,case_id,check_id},text}` | 201，候选 `{id,parent_id,workflow,status:"candidate"}` |
| `GET /comparisons` | `baseline_run_id`、`candidate_run_id` | 200，`{comparable,gate,reasons,changes}` |
| `POST /rule-versions/{id}/activate` | `{baseline_run_id,candidate_run_id}` | 200，`{workflow,active_id,previous_active_id,validation_run_id,activated_at}` |

`POST /runs` 公共字段为 `suite_id`、`suite_version`、`mode`、`rule_version_id`。`judge_profile` 可省略，默认 `off`。`offline` 附匹配套题与规则版本的 `fixture_id`，`mock/live` 附同一环境下的全套 `records`。缺题、多题、重复题、版本不符均返回 422。报告包含运行、套题、环境、裁判、评分器标识和四态计数。`checks[]` 的示例见下，引用在本题内解析。

```json
{
  "check_id": "battery_matches_evidence",
  "dimension": "evidence",
  "required": true,
  "status": "fail",
  "reason": "文案写 12 小时，本次召回的第 2 版手册写 8 小时。",
  "evidence_refs": ["output.facts.battery_hours", "trace:t1"]
}
```

错误统一为 `{"error":{"code":"RUN_BUSY","message":"已有任务正在执行","details":{}}}`。400 为 JSON 损坏，403 为来源受限，404 为资源缺失，409 为执行槽、版本或资源状态冲突，413 为体积超限，415 为媒体类型错误，422 为字段或引用错误。未完成的整套报告和未生成的单题结果返回 409。500 只返回可展示信息和错误编号。

三个写接口要求 `Idempotency-Key`。作用域为方法、路径和键，保存规范化请求摘要及成功回执。加锁后优先查重，相同键与相同内容返回原状态码和响应，内容不同返回 409 `IDEMPOTENCY_CONFLICT`。忙碌或校验失败不消耗键。规则写操作把回执和状态写入同一文件。客户端轮询建议间隔 1 秒，显式重跑时使用新键。

### 4.1 评测提交示例

这是一道图文联调题。实际启用规则时，套题还须包含独立保护题。以下请求发往 `POST /api/v1/runs`，附 `Idempotency-Key: article-baseline-001`。

```json
{
  "suite_id": "article-smoke",
  "suite_version": "1",
  "mode": "mock",
  "rule_version_id": "article-v1",
  "judge_profile": "off",
  "records": [{
    "case_id": "product_claim",
    "workflow": "article",
    "source_task_id": "a-task-71",
    "applied_rule_version_id": "article-v1",
    "environment_id": "article-test-3",
    "input_ref": "brief-7@1",
    "output": {"text": "产品续航为 12 小时", "facts": {"battery_hours": 12}},
    "trace": [{
      "id": "t1", "seq": 1, "type": "retrieval",
      "data": {"documents": [{"id": "brand-manual", "version": "2", "excerpt": "续航 8 小时"}]}
    }],
    "metrics": {"agent_elapsed_ms": 940, "agent_tokens": null},
    "artifacts": [],
    "error": null
  }]
}
```

接单后以 `{"run_id":"run-201","status_url":"/api/v1/runs/run-201"}` 响应。工作台轮询 `status_url`，进入终态后按 run ID 查报告与证据。候选使用新任务 ID 和新幂等键，同时固定套题与环境。

## 5. 从失败到规则生效

```mermaid
sequenceDiagram
    participant U as 操作者
    participant B as 项目 B
    participant A as 项目 A 测试入口
    U->>B: 导入基线记录并打开失败证据
    U->>B: 提交人工规则，创建候选
    A->>B: 读取候选规则和同版题目
    A-->>U: 导出带实际候选版本的新记录
    U->>B: 导入候选记录并查询回归差异
    alt 门槛通过
        U->>B: 确认启用
        B->>B: 在锁内重新校验并切换 active
        A->>B: 下一次任务读取新 active
    else 失败或证据不足
        B-->>U: 返回原因、变化项与证据引用
    end
```

创建候选时，B 核对来源为已完成基线中的 `fail`，来源运行的规则版本等于该工作流当前 `active`。人工填写 1～500 字的动作规则，例如「写产品参数前核对本次召回的资料版本，资料不支持时省略该参数」。规则描述通用做法，避免把原题答案或指定资料 ID 带入候选。B 复制父版本正文并追加规则。A 按候选 ID 在测试任务中加载，图文注入写作步骤，视频注入片段推荐步骤。其余任务继续读取当前 `active`。

| 回归检查 | 判定 |
| --- | --- |
| 同一实验条件 | 两次运行均完成，套题版本、冻结输入、模式、环境、评分器版本和裁判档案一致。候选的父版本和来源指向本组基线。任一关键条件缺失或不匹配时 `comparable=false`、`gate=inconclusive`。 |
| 来源题修复 | 指定检查由 `fail → pass`。仍为 `fail` 则拒绝。变为 `unknown/na` 则证据不足。 |
| 无新增退化 | 按 `case_id + check_id` 对齐。禁止新增 `fail`，原 `pass` 必须保持。候选所有适用的必测项须可判定，权限必测项须 `pass`。基线存量的非关键失败在报告中保留。 |
| 独立保护题 | 至少一条不同于来源题、使用不同输入且标记 `guard_for` 的用例。候选在该用例的关联检查须通过。`offline` 或缺保护题时给出 `inconclusive`。 |
| 汇总与启用 | 可比数据中优先报告确定失败，其次报告证据不足。全部满足才是 `pass`。启用时检查候选状态、两次运行、实际规则版本和当前 `active`，在同一写锁及原子写入中切换指针、归档旧版并记录回归 run ID。另一候选已抢先启用并切换基线时返回 409 `BASE_VERSION_CHANGED`。 |

差异按题和检查项返回 `before`、`after` 及两侧证据引用。规则正文与历史报告采用不可变内容，启动的 A 任务固定所读版本，启用影响下一次读取。Mock 回归通过只证明模拟集成环境中的效果，生效范围为本地测试工作流。

## 6. 后端工作清单

### P0 · 底座与离线评测

- [x] **B-00** 核对项目 9、10 的 `main` 与实际入口，复制项目 10 的已提交代码，发布公开仓库。保留两套示例、配置模板、运行说明、契约和测试。
- [x] **B-01** 在副本运行现有 64 项测试和 10 个离线场景。用项目 9 当前路由验证补教与召回。
- [x] **B-02** 在 `project_b/` 落地套题与记录结构，新增三道图文题和一组视频 fixture。图文包含来源题、不同参数的保护题和审核流程题。验收为 A 的公开输入只含请求字段，B 能拒绝错版、漏题和重复事件。
- [x] **B-03** 实现首批领域断言、稳定 `check_id`、四态聚合和证据定位。验收为错误参数与越界区间命中 `fail`，缺证据命中 `unknown`，场景不适用为 `na`。
- [x] **B-04** 扩展运行接单、历史、逐题结果及 JSON/HTML 报告路由，增加持久化、幂等、重启扫描和共享执行槽。验收为重复提交返回同一 ID、不同任务占槽返回 409、重启后仍能读取已完成报告。

### P1 · 图文自进化闭环

- [x] **B-05** 落地版本存储、按 ID 读规则、按工作流读 `active`、从失败项新增候选。验收为同一父版本可独立试跑多个候选，重复提交不新增版本，过期父版本或非失败项不能创建候选。
- [ ] **B-06** 在 A 的图文测试入口加入版本注入与执行记录导出，模拟模型/检索依赖。用同一版输入执行基线和候选，验收为候选报告对应另一批真实执行过测试入口的任务 ID，能从轨迹查到实际应用的版本和召回资料。
- [x] **B-07** 实现成对回归及启用事务。验收覆盖来源题修好且保护题通过、保护题变坏、缺证据、改环境、离线样本拒绝启用。两个候选竞争同一基线时只能启用一个，重复请求须返回原结果。
- [x] **B-08** 工作台串起导入、失败证据、人工补教、差异预览与确认。验收为从空规则版本走到新版本生效，下一次 A Mock 任务读到新 `active`，旧报告可查。保存演示的 run ID 和环境标识。

### P2 · 视频适配及真实运行

- [ ] **B-09** 沿用同一接口接视频片段推荐，覆盖片段越界、时长、异常恢复和需要验证的产物。验收为视频规则仅应用于视频工作流；裁剪是否完成取自 A 提供的浏览器侧产物证据。
- [ ] **B-10** 增加裁判档案、裁判证据校验和独立计量。先用可控响应跑通，后续在线验证记录模型、用量和运行次数，只有实际观察到的结果纳入在线报告。

### Mock 联调记录

在新仓库本地副本运行 `python -B -m project_b.demo`。脚本从公开用例接口读题，在每次独立 Mock 运行开始时固定规则并记录 `rule_applied` 事件，再通过 HTTP 提交整套记录。脚本用一次显式启用请求模拟人工确认。真实项目 A 的生产入口仍对应 B-06 的后续工作。页面入口为 [项目 B 工作台](http://127.0.0.1:8765/project-b)，也已在浏览器验证运行基线、补教、回归、确认启用和下一次任务加载。页面通过 `POST /api/v1/mock/article-records` 用既有 Mock 适配器生成一批新记录，再提交到 `POST /api/v1/runs` 评测和持久化。

| 阶段 | 运行 ID | 结果 |
| --- | --- | --- |
| 基线 | `6a151b7350884ebcbf77026553dbe2bf` | `article-v1` 产出 12 小时，手册为 8 小时，来源检查失败。 |
| 候选 | `743f3177b41445e4a3faba9d5f20d446` | `article-v2` 产出 8 小时，来源题修复，保护题和审核流程通过。 |
| 启用后复跑 | `d7e7d274e70947b687f3cd13346029f3` | 新任务读取 `article-v2`，来源检查通过，旧报告保留。 |

环境标识为 `mock-article-writer-1-docs-1`，实测文件见 [Mock 验收报告](demo/README.md)。10 项项目 B HTTP 集成测试覆盖回归拒绝、启用竞争、幂等、共享执行槽及服务重启。现有电商示例的 64 项单元测试通过。

### 最小演示数据

基线来源题的文案写「续航 12 小时」，本次实际召回的手册写「8 小时」。保护题使用另一产品和不同参数。人工添加「写数值前核对本次召回资料」后，候选必须修好来源题并保持保护题和审核流程通过。演示时依次展示两份报告、`check_id` 的前后证据、启用回执和下一次任务记录中的规则版本。示例数值用于联调，完成后用实际运行记录替换。

### 真实视频的评测准备

后续接入项目 A 时，用人工标注的转写和片段区间构建版本化测试集。转写以中文字符错误率（CER）、按需补充词错误率（WER）和时间戳误差衡量。片段用时间交并比（Temporal IoU）检查区间位置，并由人工抽检主题完整性及价值。浏览器导出的 MP4 需核对实际可读性与音画同步。语义裁判的判断先用独立人工标注集校准。

## 源码依据

- 项目 10 的评测执行、四态汇总、工作台与运行记录结构。 [run.py](https://github.com/NeoSongNB/Project10_AI_Test_System/blob/fcd22a5c317b209573e92a9c82ee86ebb976bea4/examples/seven_dimensions/run.py) · [evaluate.py](https://github.com/NeoSongNB/Project10_AI_Test_System/blob/fcd22a5c317b209573e92a9c82ee86ebb976bea4/examples/seven_dimensions/evaluate.py) · [server.py](https://github.com/NeoSongNB/Project10_AI_Test_System/blob/fcd22a5c317b209573e92a9c82ee86ebb976bea4/examples/seven_dimensions/server.py) · [CONTRACT.md](https://github.com/NeoSongNB/Project10_AI_Test_System/blob/fcd22a5c317b209573e92a9c82ee86ebb976bea4/examples/seven_dimensions/CONTRACT.md)
- 项目 9 的路由、纠偏、人工补教与经验召回。 [main.py](https://github.com/NeoSongNB/Project9_AI_Course_Advisor/blob/2c2b8b6782dce286850d05c7a3af5e62ca5a01c4/ai-customer-service/app/main.py) · [chat_service.py](https://github.com/NeoSongNB/Project9_AI_Course_Advisor/blob/2c2b8b6782dce286850d05c7a3af5e62ca5a01c4/ai-customer-service/app/services/chat_service.py) · [review_service.py](https://github.com/NeoSongNB/Project9_AI_Course_Advisor/blob/2c2b8b6782dce286850d05c7a3af5e62ca5a01c4/ai-customer-service/app/services/review_service.py) · [playbook_service.py](https://github.com/NeoSongNB/Project9_AI_Course_Advisor/blob/2c2b8b6782dce286850d05c7a3af5e62ca5a01c4/ai-customer-service/app/services/playbook_service.py)
