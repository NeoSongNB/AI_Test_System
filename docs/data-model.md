# 项目 B 核心数据结构

## Suite 与 Case

测试集 ID 至多 48 个字符，Case 与检查 ID 至多 64 个字符。可用小写字母、数字、下划线和短横线，首字符须为字母或数字。版本为正整数字符串。测试集拥有名称、描述、自由领域标签、一个版本下的 Case 顺序及创建和更新时间。测试集可先为空，运行须至少有一个启用 Case。

Case 含 case_id、case_version、title、description、input、turns、expected、checks、tags、enabled。input 支持 JSON。多轮 turns 是按顺序保存的用户输入对象数组，最多 20 轮，比如 { "message": "请继续" }。Case 列表可分发 input 和 turns。expected、checks 及 rubric 只供评测端使用。

### 可选解释元数据

Case 可携带独立的 explainability 对象，version 固定为字符串 "1"，scenario_goal 为可选任务目标（1–1000 字符）。checks 是以已有 check_id 为键的可选对象，每项可填写 name（1–120 字符）、purpose（1–1000 字符）及 applicability_reason（1–500 字符，仅当声明式检查显式 applicable=false）。严格验证字段、类型、长度和引用 ID，整体不超过 64 KiB。不提供时仍是原有合法 Case；描述不完整仅产生预览提示，不影响评分。例：

```json
{"version":"1","scenario_goal":"确认用户指定商品","checks":{"selected_product":{"name":"商品选择正确","purpose":"核对用户指定的商品是否被选择"}}}
```

该字段属于冻结 Case/Suite 定义而非 checks；评分指纹仍按原 expected、checks 计算。Agent 输入与 Judge 请求不包含该字段。重评分可显式提供新 explainability；未提供时对规则及解析后的预期不变的检查继承描述，删除或修改标准后不沿用失效描述。

## 声明式断言

每项填写 check_id、dimension、type、source、required。填写 expected 或 expected_ref 之一，exists 可默认 true，judge 可只填 criterion。可选 applicable=false 显式标记不适用。

| type | 预期规则与实例 |
| --- | --- |
| exists | 布尔值，默认 true。已观测的对象为空时可以确认字段不存在 |
| equals | JSON 类型和值相等，布尔值与数字分开判断 |
| contains / not_contains | 字符串子串、数组成员或对象键 |
| lte / gte | 有限数字，布尔值不参与数值比较 |
| length_equals | 字符串或数组的长度，目标为非负整数 |
| judge | criterion 提供评分指令，source 指向已观测证据。图片检查可通过 image_refs 指定 1 至 4 条图片路径 |

source 根字段可为 execution、turns、output、trace、metrics、artifacts、business_state、observation、error。接受 output.items[0].label、$.output["含点.键"]、turn:1.output.answer 等路径。expected_ref 相对于 Case 的 expected，如 expected.required_points 或 required_points。路径定位单个值。

维度为 result、retrieval、evidence、process、reliability、efficiency、security。状态优先级为 fail、unknown、pass、na。缺少观测或证据时返回 unknown。未测试维度为 na。通过率为 pass / (pass + fail)，覆盖率为 (pass + fail) / (pass + fail + unknown)，分母为零时返回 null。报告分别计算 Case 与检查项指标。重复运行的 Case 汇总采用同样的优先级，另列每次执行、耗时和裁判评分波动。

## AgentConfig、ExecutionResult

AgentConfig 按 agent_id 和 config_version 持久化。adapter_type 为 sync_http 或 async_http。request 保存相对路径、静态字段、公开输入映射和会话字段。response 保存格式、输出与证据路径。async 保存任务 ID、状态映射、轮询间隔、GET 重试次数以及可选结果接口。auth 只保存鉴权类型、环境变量引用及可选请求头名。Run 快照省略 secret_ref。

Adapter 的 ExecutionResult 保存映射后的原始 JSON 输出、可选 answer、Trace、Metrics、Artifacts、Business State 和错误。Runner 将它转换为统一 ExecutionRecord。多轮保留每轮输入及输出，记录最终一轮业务快照和产物。多轮 Trace 与指标按已观测范围汇总，完整指标缺失时为 null。

## ExecutionRecord

| 字段 | 含义 |
| --- | --- |
| record_version | 当前为字符串 1 |
| run_id、case_id、case_version、repeat_index | 本地运行、用例快照及零基执行索引 |
| source_task_id、input_ref、environment_id | 来源任务、用例输入引用和环境标识。相同运行的环境相同，每次执行的来源任务独立 |
| source、data_kind | 数据接收方式与数据标记，Fixture 标为 fixture，外部 HTTP 标为 external_http |
| execution | completed 或 failed、带时区的可选开始与结束时间、elapsed_ms、error。HTTP 运行额外记录 http_status、http_elapsed_ms 与 external_status |
| turns | 与 Case 输入一致的顺序数据，各轮含 turn_index、input、output，可选 elapsed_ms |
| output | 任意合法 JSON，包括数组、字符串、标量和 null |
| trace | 事件数组，各项含唯一 id、递增 seq、type 和 JSON 对象 data |
| metrics | agent_elapsed_ms、agent_tokens、agent_cost，未知为 null，可保留其他 JSON 指标 |
| artifacts | 产物含 id、kind、ref、version，可选 readable |
| business_state | 实际可用的业务状态快照，可供断言读取。未提供时标记未观测 |
| observation | input_output、trace、token_usage、business_state、cost，以及 HTTP 产物即 artifacts 的观测标记 |

trace=[] 且 observation.trace=true 表示观测到零个事件，false 表示本次运行缺少有效的 Trace。没有 Trace 时依赖它的检查返回 unknown 或显式 na。Fixture 模板可由运行器复制为独立记录。导入模式支持 data_kind=fixture 标记模拟输入。对多轮导入，完成且可观测的记录需包含每轮，失败可保留已完成的前缀。

HTTP 记录另含实际 Case input、本次 session_id、分轮 HTTP 状态与任务 ID，以及无效或缺失映射证据的 evidence_issues。http_elapsed_ms 统计 HTTP 请求时间，elapsed_ms 包含轮询等待在内的整体执行时间。agent_elapsed_ms 仅使用 Agent 自报数值。

API 分别保存原始输入、规范化记录和评测结果。input 最大 64 KiB，单轮输出与最终输出最大 128 KiB，单记录 Trace 最大 256 KiB 且最多 500 个事件，单记录 turns 最大 384 KiB。请求与运行总量另外受 API 限制。

## CheckResult、JudgeResult 和 Report

检查结果含 check_id、dimension、required、criterion、status、reason、evidence_refs。Case 结果通过 rule_results 和 judge_results 分开保存两类结果，同时提供 checks 兼容列表。声明式 Judge 使用 check_id、status、score（0–1 或 unknown 时 null）、reason、evidence_refs 的结构化响应，引用必须在请求所列候选中。旧语义检查仍支持验证原文引句。

图片 Judge 示例中的 source 可设为 output，image_refs 可设为 ["artifacts[0].ref"]。指定路径必须连接到实际执行记录中的图片。支持可从外部访问的 HTTPS 图片 URL，以及记录大小限制内的 PNG、JPEG 或 WebP Base64 data URL。方舟 Responses API 按声明顺序接收 input_image。缺少任一所需图片时，该检查直接记为 unknown。视觉检查的 pass 或 fail 须引用至少一张已传入的图片。

Judge usage 单独保存 model、tokens、input_tokens、output_tokens、elapsed_ms、cost 和 currency。按显式配置的输入、输出单价估算成本。缺少用量或单价时 cost 为 null。裁判错误保留原因，确定性检查由自己的证据判定。

HTML 和 JSON 报告固化每次执行的数据来源、Suite 和 Case 版本、评分配置、结果与证据。重评分沿用记录来源并携带新评估版本。原报告仍可独立打开。

新报告附 explanation_version="1" 和 case_contexts（以 case_id 索引冻结的场景、输入、目标与检查描述/已解析预期）。保存的 cases/checks、summary、status、reason 和 evidence_refs 不变。解释读取按 Run/Case/Repeat 查找相同执行记录，实际值区分 observed（包括 JSON null、false、0、空串、空集合）、unobserved、missing、unavailable、not_applicable。存在性可额外输出 exists 布尔值，长度规则可输出实际长度；大值给出截断预览并保留原记录。旧报告不回写，缺快照时仅展示可由已存结果核实的预期、原因及证据。


## Trace 中心数据

启用 PostgreSQL 时，Trace 使用 Alembic 创建的 `trials`、`traces`、`spans`、`evidence`、`snapshots`、`trace_imports` 和 `trace_delivery`。本地文件模式使用同目录的 `traces.sqlite3`。逻辑关系为 Run → Case 执行任务 → Trial → 调用轮次 Trace → Span。

| 记录 | 标识及字段 |
| --- | --- |
| Trial | `trial_id`，Run、Case、repeat_index、Agent；同一 Run 中 Case 与 repeat 的组合唯一 |
| Trace | `(agent_id, trace_id)`，Run、Trial、Case、turn_index、平台配置版本、SDK 声明版本、来源、开始和结束、耗时、执行状态、采集状态、SDK 接收及预期计数、旧事件计数、可用 Token、关联异常及创建更新时间 |
| Span | SDK 按 `(agent_id, trace_id, span_id)` 去重；历史事件在独立来源中保留原 ID、seq、type、data，无记录的父节点及时间保持未知；SDK 模型、工具、Skill、Token 通过 metadata 扩展 |
| Raw Evidence | 来源、UTF-8 规范化内容摘要、接收时间、批次 ID、脱敏后内容及对应 Span ID |
| Snapshot | `snapshot_id`、Trial、生成时间、对应版本的 Trace 与 Span。重评分可显式选用同一 Trial 的其他快照 |

SDK 上传状态为 missing、collecting、partial、complete 或 empty。完整需同时具有结束标记、预期数量和可达根的父子图。HTTP 返回显式事件数组时，按该通道的可见范围确认完整或空。未知耗时和 Token 保持 null；总耗时按有效时间范围计算。双通道的整体 Token 优先使用明确映射的 HTTP 指标，其次使用完整 SDK Trace 唯一根 Span 明确声明的 `metadata.token_usage.total_tokens`。

新增 ExecutionRecord 字段包括 `trial_id`、`trace_refs`、`trace_snapshot_id`、`trace_collection_status`、`trace_spans` 和 `trace_spans_complete`。旧 `trace`、`observation.trace` 保持语义。SDK Span 中的 `trace_ref` 及判定的 `trace_evidence_refs` 提供稳定定位信息，包含 Agent、Trace、Span、来源、快照与字段路径。已知 Span 的观测字段可用于判断；缺失字段依据完整性降级。

## 在线运行、策略与评测任务

| 逻辑实体 | 保存位置与字段 |
| --- | --- |
| OnlineExecution | 从 Collector 的无 Run/Trial 记录派生。以 agent_id、agent_version、environment_id、业务 task_id 聚合；无业务任务标识时用 Trace ID。按在线记录引用原 Trace 和 Span。 |
| SamplingPolicy | 配置表按 kind、id 和 revision 保存。包含抽样比例、条件、已发布规则快照、超时及每小时和每日限额。最近一次扫描记录合格样本、抽中样本及已派发任务数。 |
| OnlineEvaluation | 保存来源任务、策略版本、Evaluator 版本、证据快照、四态结果、状态、失败原因、时间、复核及候选 ID。去重键包括来源任务、策略版本、评分版本和快照摘要。重评分另建记录。 |
| MonitoringRule 和 AlertEvent | 监测规则版本、已结束的统计窗和连续触发状态独立保存。事件保存实际值、阈值、有效样本、证据和处理历史。 |
| PatrolPlan 和 PatrolExecution | 计划保存已发布测试集、Agent 配置、隔离环境、评分配置、周期、阈值。执行记录有计划版本、时间槽、状态、Run ID 及报告地址。Run 的 traffic_source 为 patrol。 |

输入、输出和业务状态缺失时，在线 ExecutionRecord 记录相应观测状态。真实 JSON null 可作为已观测值。可信业务 Outcome 须经本地操作员明确核实；SDK 自声明不会参与任务完成率。处理输入输出字段前会检查脱敏状态。默认有界的 Span 证据快照保存定位信息及合规的可读字段。超出快照预算的证据保留在 Trace 中心。

延迟、Token、成本和调用成功率返回数值及有效样本、分母、覆盖率。耗时分位数采用线性插值。重投和冲突按 UTC 分钟写入 Trace 存储。完整率按实际接收 Trace 计算，业务总请求覆盖率在缺少全量任务计数时为未知。在线质量按策略、版本与抽样来源出具分母。已判定通过率分母为 pass + fail，覆盖率分母为 pass + fail + unknown。

## 本轮基础设施改造的数据边界

- PostgreSQL 通过 Alembic revision `0001_centers` 建表。可变证据、快照、配置体、结果及在线幂等回执使用 JSONB。Trace 时间保持协议兼容的 UTC 文本格式，在线任务延续 UTC epoch 秒。
- Trace 与 Span 使用复合主键和外键。Trial 固定 Run、Case 和 repeat_index 的唯一组合。在线评测引用证据快照，复核引用评测。离线 Run 关系仍由文件中的业务 ID 维护。
- Trace 列表使用 SQL 分页，排序以时间、Agent ID 和 Trace ID 消除同秒歧义。在线评测列表在数据库执行筛选及分页。
- Run 的 `status.json` 在同一次原子替换中保存进度和最近 128 个 SSE 事件。API 公布最新事件游标和进度，保留旧状态及报告结构。
