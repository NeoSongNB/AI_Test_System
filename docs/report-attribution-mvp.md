# 报告与归因中心（阶段二 MVP）

## 业务流程

在「报告与归因」选择已完成的离线 Run 或在线抽样 → 打开失败 Rubric → 查看冻结检查证据及 Trace → 人工确认根因或标记证据不足 → 回流至 Case 候选池 → 由 Case 中心人工审核。

- 自动归因建议仅为基于已观察失败维度的排查方向，不是 LLM 生成或自动确认的根因。无可核实证据时不生成建议。
- 离线归因绑定 Run、Case、执行轮次和 Check。在线归因绑定 Evaluation 与 Check，并保存 Online Execution、Agent 配置版本、证据快照和 Trace 引用。两个入口均保留原始自动判定。
- 同一失败只创建一条归因；同一归因的候选回流幂等，并保留候选 ID。回流后归因不可更改。
- 离线候选来源为外部 HTTP 或已提交的执行记录。验收用的本机模拟 HTTP 样本使用隔离数据目录；线上候选由已保存的在线证据回流。
- 已确认归因可进入迭代中心。在线归因先回流候选，再选择使用同一 Agent 配置和检查项的离线基线。在线归因保留独立证据，离线 Run 提供回归用例或用于重评分的执行记录。
- 归因记录本轮使用与现有本地 Case 中心相同的原子 JSON/目录锁方案，后续可迁入统一存储。

## 指标口径

新报告的 `summary.task_metrics` 与归因页一致；归因页也可基于旧报告重算，不改旧报告。

- `task_completion`: 仅提交记录或外部 HTTP 执行的结果维度。它代表配置的任务结果检查，并非独立验证的真实业务完成率。
- `repeated_success`: 每个 k（1 到配置的 repeat_count）固定取同一 Case 第 1 到第 k 次运行。Pass@k 为至少一次通过；Pass^k 为全部通过。缺失轮次和证据不足记为未知。已观察到一次通过即可确认 Pass@k，已观察到一次失败即可判定 Pass^k 失败。其他结论仍需完整可判定的轮次，完整组数量单独统计。全部 NA 的完整组记为不适用。
- 通过率分母为已判定（pass + fail）样本；可判定覆盖率分母再包含 unknown。NA 不进入两者分母。排除 fixture/mock/synthetic 等，不外推为生产可靠性。

## 接口（统一 /api/v1 前缀）

| 方法 | 路由 | 功能 |
| --- | --- | --- |
| GET | /attributions/runs/{run_id} | 该已完成 Run 的任务指标、失败及已有归因 |
| GET | /attributions/online-evaluations/{evaluation_id} | 已完成在线抽样的失败 Rubric 及已有归因 |
| GET | /attributions?run_id=&evaluation_id=&status=&offset=&limit= | 列表（筛选均可省略） |
| POST | /attributions | 离线传 run_id、case_id、repeat_index、check_id；在线传 evaluation_id、check_id |
| GET | /attributions/{id} | 详情 |
| POST | /attributions/{id}/review | revision、status(confirmed/insufficient)、reason；category、evidence_refs、reviewer 可选，确认时 category 和证据必填 |
| POST | /attributions/{id}/case-candidate | 空对象；回流已确认真实失败 |

## 集成（独立模块）

- API 将 Backend 和在线评测中心传入 `attribution_api.route`，复用 Case 中心的候选写入接口。
- web.py 允许静态文件 attribution.js；index.html 加 defer 脚本、侧栏入口 data-view="attribution"、section #view-attribution 内 div #attribution-center-root。
- app.js 注册 attribution view，并在 renderNavigation 调用 attributionActivate(state.view === "attribution")（脚本存在时）。
- 报告生成无需额外修改，reports.build_report 和 render_report 自动包含指标。

## 验收

`python -m unittest discover -s tests -p test_stage2_feedback.py -v` 使用独立工作台和本机 HTTP/SDK Demo，覆盖两轮执行指标、失败 Rubric 定位冻结 Span、离线与在线归因、候选回流和两个迭代闭环。真实 Agent 验收另使用本地模型输出的已保存执行记录，复用证据完成 Chrome 归因、Trace 导航与人工发布。真实执行与模拟回归用独立数据目录。
