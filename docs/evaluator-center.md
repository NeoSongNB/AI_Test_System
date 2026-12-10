# Evaluator 中心（阶段二 MVP）

## 职责

- 将独立的评测器版本与原始业务 Case 分开。可以创建和编辑草稿、发布不可变 Rubric 快照，以及从历史版本派生。
- 评分仍由既有 Grader / LLM Judge 执行；用户可选择已完成 Run 及某一已发布版本进行重评分，不调用被测 Agent。
- `must_pass`、`high_risk` 属于门禁；`diagnostic` 不参与门禁。未获取必要证据记为 unknown，不伪造通过。
- 人工评测单独保存，保留自动判定。同一检查支持多个评测员的独立结论，在线复核和离线 Run 可共用校准集。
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
| PATCH | versions/{version_id} | 更新草稿 title、description、rubrics。已发布版本返回 409 |
| POST | versions/{version_id}/publish | 发布，空 JSON 对象 |
| POST | rescores | 指定 version_id、source_run_id；需 Idempotency-Key |
| GET | rescores | 重评分任务状态 |
| GET | rescores/{run_id} | 已完成运行的分类结果与门禁 |
| GET | online-reviews?offset=0&limit=50 | 在线复核队列，待复核优先 |
| GET | online-reviews/{review_id} | 查看冻结的评分、证据、Trace 引用和当前复核进度 |
| POST | reviews | check_id、reviewer、status、reason。离线指定 run_id、case_id 及可选 repeat_index，在线指定 online_review_id |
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

EvaluatorCenter 将评测器、人工判定和校准结果保存在工作台数据目录下的 `evaluator-center.json`，由工作台锁保护并原子替换。在线待办沿用在线仓储中的复核 ID，按冻结结果和已提交的人工判定计算进度。

## 在线复核与校准

1. 在在线评测详情点击「提交人工复核」后进入 Evaluator。评分出现 unknown 时会自动创建复核待办。
2. 从复核队列选择检查项，查看原自动结果、冻结输入输出及关联 Trace，提交人工判定。手动发起的待办覆盖评测的检查项，自动发起的待办覆盖触发复核的 unknown 项。待办的检查项均有人工判定后，状态变为「已复核」，同一检查仍可由其他评测员独立判定。
3. 确认人工判定加入校准集，再选择草稿或已发布版本，使用相同冻结证据运行确定性评分并查看人机及人人一致性。旧评分、人工结论和新的校准结果各自保留。

## 联调检查

在仓库根目录运行 `python -m unittest discover -s tests -p test_evaluator_center.py -v`。测试包含编辑和发布、离线及在线冻结评测器、分类门禁、Judge 回环 HTTP Fixture、原记录重评分、在线复核、校准及重启读回。

可用 Chrome 和 Node 22 运行 `node tests/test_online_ui.mjs reports/evaluator-stage2-browser`。通过 `PROJECT_B_TEST_PYTHON` 选择项目 Python。浏览器从 SDK 样本的在线评测详情进入 Evaluator，提交人工判定后创建、编辑、发布标准，最后在同一证据上校准。

## 边界

评测员以工作台填写的名称区分。在线评分和校准使用确定性评分，未启用裁判的语义 Rubric 返回 unknown。离线运行及重评分可显式启用已配置的 Judge。自动评分沿用各次执行的冻结版本，人工判定单独留存。
