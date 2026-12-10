# Evaluator 中心（阶段二 MVP）

## 职责

- 将独立的评测器版本与原始业务 Case 分开：创建草稿、发布不可变 Rubric 快照、从历史版本派生。
- 评分仍由既有 Grader / LLM Judge 执行；用户可选择已完成 Run 及某一已发布版本进行重评分，不调用被测 Agent。
- `must_pass`、`high_risk` 属于门禁；`diagnostic` 不参与门禁。未获取必要证据记为 unknown，不伪造通过。
- 人工评测单独保存，自动判定保持原样；同一检查支持多个评测员的独立结论。
- 专家确认某条人工结论后加入固定校准集，按评测器版本计算四态混淆矩阵、可判定一致率、人机与人人一致性。校准结果有独立 ID，可绑定到迭代记录。

## Rubric 定义

```json
{
  "evaluator_id": "shopping",
  "title": "购物评测器",
  "rubrics": [
    {
      "category": "must_pass",
      "check": {"check_id": "correct", "dimension": "result", "type": "equals", "source": "output.status", "expected": "complete"}
    },
    {
      "category": "diagnostic",
      "check": {"check_id": "latency", "dimension": "efficiency", "type": "lte", "source": "metrics.agent_elapsed_ms", "expected": 5000}
    }
  ]
}
```

可按需添加 `case_ids` 以指定适用 Case。支持原有声明式检查及 expected_ref；所引用的预期值在实际关联的 Case 快照中验证。 `required` 由分类派生。

## 接口

全部接口以 `/api/v1/evaluator-center/` 开头。

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | versions?status=published | 已发布评测器版本列表（不带 status 则全部） |
| POST | versions | 创建独立评测器草稿；可选 parent_version_id |
| GET | versions/{version_id} | 获取冻结定义 |
| POST | versions/{version_id}/publish | 发布，空 JSON 对象 |
| POST | rescores | 指定 version_id、source_run_id；需 Idempotency-Key |
| GET | rescores | 重评分任务状态 |
| GET | rescores/{run_id} | 已完成运行的分类结果与门禁 |
| POST | reviews | run_id、case_id、check_id、reviewer、status、reason；可选 repeat_index |
| GET | reviews?run_id=... | 人工评测记录 |
| POST | calibration/samples | review_id、kind、confirmed_by；可选 note |
| GET | calibration/samples | 固定校准集 |
| POST | calibration/compare | version_id；可选 sample_ids。持久化一致性及逐样本结果 |
| GET | calibration/results/{calibration_id} | 冻结的校准结果 |

## 主分支集成

1. 在 API dispatch 中 import evaluator_api；若 evaluator_api.handles(resource)，返回 evaluator_api.route(backend,resource,query,handler)。
2. web.py ASSETS 加入 `/project-b/evaluator-center.js`、`/project-b/evaluator-center.css`。
3. index.html 加入对应 link、defer script、菜单 data-view=evaluator 和 section #view-evaluator，内有 div #evaluator-center-root。
4. app.js views 增加 evaluator，renderNavigation 调用 evaluatorActivate(state.view === "evaluator")。
5. Backend.start / rescore 接收可选 evaluator_version_id，调用 `apply_to_suite(backend,suite,version_id)` 获取独立 Run 评分快照（保留原有 Case）；Run 保存 version_id、snapshot_hash 及分类映射。对评分结果按分类处理门禁。未选择评测器时维持原入口行为。
6. 在线评测策略复用同一个冻结版本、固定必要 Rubric 及证据快照。

EvaluatorCenter 当前数据使用工作台数据目录中的单文件 `evaluator-center.json`，原子替换且由工作台 backend lock / writer lock 保护，不修改历史报告；后续可替换存储层，HTTP API 与 ID 不变。

## 边界

本地个人工作台，暂无评测员账户权威身份或多租户分派。校准默认不调用付费 LLM，语义 Rubric 返回 unknown；真正的 LLM Judge 校准与在线复核队列的统一接入属于后续联调。人工评测结果不自动覆盖历史报告。只有已完成且可定位证据的 Run 支持人工评测及校准。
