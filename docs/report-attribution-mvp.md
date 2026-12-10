# 报告与归因中心（阶段二 MVP）

## 业务流程

选择已完成的离线 Run → 查看任务结果指标及失败检查项 → 从冻结报告创建一条归因记录 → 定位实际证据 → 人工确认根因/标记证据不足 → 确认后将实际执行回流至 Case 候选池 → 由 Case 中心人工审核。

- 自动归因建议仅为基于已观察失败维度的排查方向，不是 LLM 生成或自动确认的根因。无可核实证据时不生成建议。
- 一条归因绑定 Run、Case、执行轮次和 Check。原始判定不变，归因不修改评分报告。
- 同一失败只创建一条归因；同一归因的候选回流幂等，并保留候选 ID。回流后归因不可更改。
- Fixture/模拟样本不能作为真实 Case 回流来源。当前归因面向已完成的离线评测，线上归因后续关联。
- 归因记录本轮使用与现有本地 Case 中心相同的原子 JSON/目录锁方案，后续可迁入统一存储。

## 指标口径

新报告的 `summary.task_metrics` 与归因页一致；归因页也可基于旧报告重算，不改旧报告。

- `task_completion`: 仅提交记录或外部 HTTP 执行的结果维度。它代表配置的任务结果检查，并非独立验证的真实业务完成率。
- `repeated_success`: 每个 k（1 到配置的 repeat_count）固定取同一 Case 第 1 到第 k 次运行。Pass@k 为至少一次通过；Pass^k 为全部通过。缺轮次的组标为未知；全部 NA 的组不适用。存在未知结果时，仅在已知结果足以逻辑确认通过/失败时判定。
- 通过率分母为已判定（pass + fail）样本；可判定覆盖率分母再包含 unknown。NA 不进入两者分母。排除 fixture/mock/synthetic 等，不外推为生产可靠性。

## 接口（统一 /api/v1 前缀）

| 方法 | 路由 | 功能 |
| --- | --- | --- |
| GET | /attributions/runs/{run_id} | 该已完成 Run 的任务指标、失败及已有归因 |
| GET | /attributions?run_id=&status=&offset=&limit= | 列表（筛选均可省略） |
| POST | /attributions | 创建/获取：run_id、case_id、repeat_index、check_id |
| GET | /attributions/{id} | 详情 |
| POST | /attributions/{id}/review | revision、status(confirmed/insufficient)、reason；category、evidence_refs、reviewer 可选，确认时 category 和证据必填 |
| POST | /attributions/{id}/case-candidate | 空对象；回流已确认真实失败 |

## 集成（独立模块）

- api.dispatch 引入 attribution_api，使用 `if attribution_api.handles(resource): return attribution_api.route(backend, resource, query, handler)`。
- web.py 允许静态文件 attribution.js；index.html 加 defer 脚本、侧栏入口 data-view="attribution"、section #view-attribution 内 div #attribution-center-root。
- app.js 注册 attribution view，并在 renderNavigation 调用 attributionActivate(state.view === "attribution")（脚本存在时）。
- 报告生成无需额外修改，reports.build_report 和 render_report 自动包含指标。

## 验收边界

纯指标用例 2 项通过；Python 编译、JavaScript syntax 检查通过。归因单元测试、浏览器、与 Case/Trace/其他开发线联调需安装依赖后执行。本轮不调用外部模型、不进行企业级压测。
