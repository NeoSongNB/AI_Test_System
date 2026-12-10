# 迭代中心（轻量 MVP）

## 业务边界

- **Agent 迭代**：已完成的外部 Agent 运行中的失败 Case/检查 → 提出变更方案 → 人工修改 Prompt / Skill / 工具等并保存 Agent 新配置版本 → 使用原评分标准独立运行候选版本 → 比较目标与退化项 → 人工审核。候选必须是同一 Agent 的不同配置版本；同一执行记录重评分或 Fixture 不可作为 Agent 改进证据。
- **评测标准迭代**：校准来源 → 提出 Rubric / Judge 改动 → 用同一执行记录重新评分 → 人工校准确认。比较验证评测集、环境、轮次、执行来源及实际归一化执行记录指纹（仅排除运行 ID），包含 Trace 快照 ID，避免将证据更新误判为评分器效果。独立 Evaluator 版本需关联其校准结果；若基线也有关联校准结果，两者必须使用相同样本和人工参考标签。
- **审批**仅保存人工确认记录，不自动发布评测标准，不修改外部 Agent，不调用模型，不部署。候选标准发布及 Agent 配置登记仍由所属中心完成。人工输入的归因 ID 是可追溯引用，本模块不操作归因记录。
- 基础持久化使用现有 Workbench 单机数据目录中的 `iterations.json`，通过 Backend 锁与原子写入保证单机并发安全；无全局多租户 / 大规模并发声明。

## API / 状态

| Method | Path | 说明 |
| --- | --- | --- |
| GET | /api/v1/iterations?kind=agent&status=draft&offset=0&limit=20 | 分页及过滤 |
| GET | /api/v1/iterations/{id} | 详情、比较与历史 |
| POST | /api/v1/iterations | 创建方案 |
| POST | /api/v1/iterations/{id}/compare | 绑定已完成的候选运行并比较；已审核后不可修改 |
| POST | /api/v1/iterations/{id}/review | 人工审核通过或驳回 |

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

比较体为 `{"candidate_run_id":"<候选运行ID>"}`；评分迭代可另传 `candidate_calibration_id`，独立评测器版本必须提供。审核体为 `{"decision":"approve","reviewer":"人工审核人","reason":"审核依据"}`。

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

## 验证边界

独立静态语法检查已执行；小范围 `tests/test_iteration_center.py` 用于持久化、回归不可比、审核防护和执行证据变化。环境缺少项目要求的 SQLAlchemy，当前未运行通过该测试。实际浏览器/API 联调、真实模型及压测留待集成。
