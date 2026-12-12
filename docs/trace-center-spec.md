# 项目 B 阶段二 Trace 中心实现规格

日期 2026-12-07。需求方为项目 B。基线为 GitHub main 的 255e80c。

## 现状与范围

现有工作台由 examples/seven_dimensions/server.py 提供，本地 JSON 数据和评测结果按 Run 组织。真实 Web 入口位于 examples/seven_dimensions/web/project-b/。最新设计原型为 frontend-design/agent-evaluation-prototype.html。Runner 现有同步、异步和多轮 HTTP 路径保留。SDK v1 的 Schema、运行时校验和重试契约作为上报依据，现有 Agent 业务响应和历史报告继续兼容。

Trace 中心负责采集、保存、查询和展示执行证据。执行中心分配关联标识，Evaluator 判断 Rubric，报告储存固定的证据引用。本阶段不扩展自动插桩、在线评测、自动归因及 Agent 自进化，不采集模型不可见的内部推理。

## 数据与可信边界

- 在工作台数据目录增加 SQLite Trace Repository。独立保存 Trial、Trace、Span、脱敏来源批次和不可变快照。事务提交完成后返回 ACK，失败整批回滚。标识按 Agent 隔离，内容摘要用于精确重投及冲突检测。
- Run/Trial/Trace 由执行中心生成并提前写入。每个实际的 Agent 调用拥有独立 Trace ID。异步执行方需把提交请求中的上下文带进执行任务。
- SDK 在线上报可省略关联。关联上报必须匹配预分配的 Agent、Run、Trial 和 Trace。工作台按本地 Agent 环境配置绑定上报密钥，查询、导入、导出继承同源回环访问控制。
- 原始证据保存脱敏内容、来源、内容摘要和接收时间。SDK 根据 v1 结束记录和父子图计算完整性，缺失和迟到数据不影响业务执行终态。无证据为 missing，尚未结束为 collecting，结构异常或有缺口为 partial，明确零节点为 empty。
- HTTP 旧事件保留 seq 和来源，缺失父子关系、时间和 Token 保持未知。HTTP 与 SDK 来源并存，指标沿用 HTTP 明确映射，SDK 展示明确上报的指标。导入为外部参考证据，保留用户确认的来源标识，不通过自声明写入真实 Run。
- 评测结束时在有界窗口内捕获 Trial 快照。迟到证据更新实时 Trace，报告继续读取其快照。用户显式创建或指定快照后可使用现有重评分入口重复判断，无需调用 Agent。原有 trace 和 observation.trace 保持兼容，Evaluator 通过稳定引用消费支持的 SDK 证据类型。

## 接口与页面

接口均位于 /api/v1。POST /traces 复用 SDK v1。GET /traces、/traces/summary 共用组合筛选，列表只返回概要。按 Agent 和 Trace ID 读取详情、Span 列表、单 Span、脱敏原始批次及导出。导入采用 validate 预览与再次校验后确认写入。Run/Trial 路径提供关联查询及显式快照创建，重评分接受 Trial 到快照的选择。

Trace 中心沿用原型的蓝色强调、白底卡片、状态标记及左右分栏。列表包含五项聚合指标、过滤、分页和导入导出。详情以调用树和同尺度瀑布时间轴呈现，有序保留无有效时间的旧事件。Span 详情包含概览、输入、输出、元数据、异常和 JSON。报告通过 URL 定位固定快照中的节点和字段。回到 Run/Trial 和 Agent 的交互使用现有工作台入口。

链接含 Span ID 和来源时，定位使用这两个字段。如果指定节点缺失，或省略来源时同一 ID 对应多个节点，页面保留 Trace 总览并提示原因。

## 实施与验收

1. 实现 v1 校验、授权、SQLite 原子写入、脱敏、结构检查、查询及文件导入。
2. 打通 Runner、HTTP Adapter、SDK 上报、冻结快照、Evaluator 和重评分。
3. 实现真实 Web 列表、详情、导入导出和报告跳转。
4. 验证协议正常与异常、乱序、空 Trace、冲突回滚、重启持久化；验证同步及异步无副作用 Agent 使用现有 SDK，覆盖多轮、重复、双通道、迟到和快照。
5. 浏览器从注册和评测流程进入报告，定位具体 Span，刷新与切换视图；回归旧数据和现有测试。
6. 更新架构、数据模型、API、SDK 接入与验证报告，完成本地服务复验及目标分支交付。

## 上线与回退

新库由工作台在数据目录自动初始化，现有 JSON 无需迁移。先在隔离数据目录验证再使用日常数据。回退时停止新工作台，保留 SQLite 与 Run 数据备份，旧版本仍可读取原有 ExecutionRecord 字段。新快照浏览和上报由支持 Trace 中心的版本提供。
