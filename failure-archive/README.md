# Project B Failure Archive

2026-12-06 · 项目 B（Agent 评测台）收尾快照。截图取自 Chrome 中运行的版本 [`661f8cd`](https://github.com/NeoSongNB/AI_Test_System/tree/661f8cd7b84fff0feab72868c4fdc9702b4638f5)。归档记录了停止继续迭代时的页面和操作路径。

## 从网页实际执行的用例

在隔离实例中注册仓库自带的同步 HTTP 购物 Mock，从「开始评测」进入套题导入，只保留 `shopping_001`（正常加购），设置执行一次并提交。该次 HTTP 请求成功，购物车中 `P102` 数量为 1，14 项检查全部通过，产生 `get_product` 和 `add_to_cart` 两条工具调用轨迹。真实模型与 LLM Judge 请求均为 0。[运行摘要](run-summary.json)

![本次新运行在工作台中显示的评测结果](screenshots/07-fresh-run-results.png)

## 归档时看到的问题

- 发起评测前，注册 Agent 要填写包含请求、响应及证据映射的 JSON。新建用例同样从 JSON 开始，导入预览列出字段要求和说明完整性提示。
- 本次用例通过后，判定分散在结果表、七维矩阵、检查卡片、执行记录和轨迹中。样例缺少检查名称和目的说明，卡片显示「未命名检查」和「未填写评测目的」，需要再读字段路径和预期值才能弄清判定。
- 历史记录 `7516640c…9f38` 在「运行历史」显示「已完成」，打开报告才看见 12 次外部执行全失败、114 项证据不足。进入单题的执行记录后，能看到 HTTP 200 和 `OUTPUT_MAPPING_ERROR` 并存。该记录来自此前的映射故障，本次只读回看。另一条历史购物记录 114 项通过，两条记录在历史比较中被标为「条件不可比」。
- 本次验证覆盖购物 Mock 的实跑链路与界面，真实 Agent、真实 Judge 和目标用户的使用体验仍待验证。

## 截图索引

| 页面 | 截图 |
| --- | --- |
| 工作台 | [桌面首页](screenshots/01-workbench.png) · [移动宽度](screenshots/25-mobile-workbench.png) |
| Agent 管理 | [注册表单](screenshots/03-agent-registration.png) · [管理列表](screenshots/04-agent-management.png) · [配置与版本](screenshots/26-agent-config-version.png) |
| 测试集与用例 | [测试集管理](screenshots/02-test-catalog.png) · [创建测试集](screenshots/27-suite-creation.png) · [创建用例](screenshots/18-case-creation.png) · [单题标准](screenshots/28-case-standard.png) |
| 网页发起评测 | [套题导入预览](screenshots/05-suite-import.png) · [单用例执行配置](screenshots/06-external-agent-run-setup.png) |
| 本次运行结果 | [评测结果](screenshots/07-fresh-run-results.png) · [执行与证据覆盖](screenshots/08-agent-evidence-coverage.png) · [单题概览与七维矩阵](screenshots/09-case-overview-and-dimensions.png) · [检查卡片](screenshots/10-check-cards.png) · [检查列表](screenshots/11-check-list.png) |
| 本次运行证据 | [执行轨迹卡片](screenshots/12-trajectory-cards.png) · [执行轨迹 JSON](screenshots/13-trajectory-json.png) · [执行记录](screenshots/14-execution-record.png) · [HTML 报告](screenshots/15-html-report.png) |
| 运行与规则 | [本次运行历史](screenshots/16-run-history.png) · [规则版本](screenshots/17-rule-versions.png) |
| 历史购物运行 | [114 项通过](screenshots/19-historical-shopping-passed.png) · [114 项证据不足](screenshots/20-historical-shopping-evidence-missing.png) · [HTTP 200 与映射错误](screenshots/21-historical-mapping-error.png) · [历史列表状态](screenshots/23-historical-run-status.png) |
| 历史对比与重评分 | [回归结果](screenshots/22-historical-run-comparison.png) · [展开前后标准与证据](screenshots/29-historical-comparison-evidence.png) · [重新评分表单](screenshots/24-rescore-setup.png) |
