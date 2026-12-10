# 迭代中心（轻量 MVP）

## 业务边界

- **Agent 迭代**：选定失败 Case 和 Rubric，登记 Prompt、Skill 或工具的调整方案。保存同一 Agent 的新配置版本后，用同一评测集版本和评分标准独立执行。两次外部 HTTP Run 填入相同的 `environment_id`，例如 `sandbox`。省略时沿用旧的版本专属环境标签，不同标签的 Run 无法确认可比。迭代中心显示目标修复、新增失败和缺失证据，保留人工审核记录。
- **评测标准迭代**：将人工标签纳入校准集，为 Rubric 建立候选草稿。试评复用同一份执行记录和 Trace 快照，保留原运行报告及原自动判定。比较校验评测集、环境、轮次和归一化执行记录指纹。候选校准须使用试评的同一 Rubric 快照。关联基线校准时，两次校准须使用相同样本及人工参考标签。
- 评测标准人工审核通过后，可以显式发布已校准的 Rubric。若草稿在试评、审核或发布之间修改，需要重新试评并校准。Agent 候选需由维护者自行修改和部署。
- 已确认的离线归因引用须对应基线 Run、Case 和检查项。已确认且完成候选回流的在线归因，可作为同 Agent 配置及检查项的独立来源链接。
- 基础持久化使用现有 Workbench 单机数据目录中的 `iterations.json`，通过 Backend 锁与原子写入保证单机并发安全；无全局多租户 / 大规模并发声明。

## API / 状态

| Method | Path | 说明 |
| --- | --- | --- |
| GET | /api/v1/iterations?kind=agent&status=draft&offset=0&limit=20 | 分页及过滤 |
| GET | /api/v1/iterations/{id} | 详情、比较与历史 |
| POST | /api/v1/iterations | 创建方案 |
| POST | /api/v1/iterations/{id}/candidate-rescore | 使用同一个 Run 的执行记录试评未发布草稿，返回候选 Run |
| POST | /api/v1/iterations/{id}/compare | 绑定已完成的候选运行并比较；已审核后不可修改 |
| POST | /api/v1/iterations/{id}/review | 人工审核通过或驳回 |
| POST | /api/v1/iterations/{id}/release | 显式发布审核通过且 Rubric 快照未改变的版本 |

所有写入须使用 JSON、幂等键。创建示例：

```json
{
  "kind": "agent",
  "title": "修复目标失败",
  "change": "人工修改对应提示词并登记新版本",
  "baseline_run_id": "<已完成运行ID>",
  "source": {
    "case_id": "<失败Case>",
    "check_id": "<失败检查>",
    "attribution_id": "<可选归因引用>"
  }
}
```

`planned_version` 可选（Agent 配置版本、Evaluator 版本 UUID 或评分指纹）。评测标准方案 `kind=evaluator` 来源可提供基线 `calibration_id`（真实校准结果 ID）或 `note`（人工校准来源说明）。

在线归因 ID 使用 `source.online_attribution_id`，可与 `attribution_id` 同时关联。试评提交 `{"version_id":"<草稿版本ID>"}`，缺省 Judge 关闭。比较提交 `{"candidate_run_id":"<候选运行ID>"}`，使用独立评测器的候选另传 `candidate_calibration_id`。审核提交 `{"decision":"approve","reviewer":"人工审核人","reason":"审核依据"}`。发布提交空 JSON 对象。

状态：draft → compared → approved / rejected。比较可重复绑定，保留历史；审核后必须建立新方案。Agent 通过需可比、来源失败修复、无新增失败且无必过证据缺口或权限必过失败。评分迭代只提供 reviewable 前提（同证据，实际评分版本不同，匹配校准），人工判断是否修复误判；不将其运行差异当作 Agent 提升。

## 整合

- `project_b/api.py` 中导入 `iteration_api`，在原 dispatch 的通用路由之前添加：
  ```python
  if iteration_api.handles(resource):
      return iteration_api.route(backend, resource, query, handler)
  ```
- `project_b/web.py` 的 ASSETS 注册 `/project-b/iteration.js` 为 `text/javascript`、`/project-b/iteration.css` 为 `text/css`。
- 页面加载上述 CSS、defer JS；增加 `data-view="iteration"` 导航、`section id="view-iteration" hidden` 及其子节点 `div id="iteration-center-root"`。
- 主 JS `views` 添加 iteration，`renderNavigation()` 调用 `iterationActivate(state.view === "iteration")`（如其他中心，使用 typeof guard）。隐藏此页全局测试集选择框。

## 验收

`python -m unittest discover -s tests -p test_stage2_feedback.py -v` 覆盖模拟 HTTP Agent 两个配置版本的固定标准回归、不同环境下拒绝比较、草稿试评、相同执行记录校验、原报告保留及人工发布。阶段二验收同时在 Chrome 对真实本地模型 Agent 的已保存 FAQ 输出完成校准、同证据重评分与发布。真实 Agent 配置版本的重新执行与回归提升留待独立验证。
