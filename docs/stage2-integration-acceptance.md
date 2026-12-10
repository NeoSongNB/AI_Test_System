# 阶段二集成验收

验收日期为 2026-12-10。四条独立开发线基于 `243309f`，汇总至 `feat/stage2-parallel-mvp`。

## 验收结果

| 开发线 | 已实现并验证 | 证据 |
| --- | --- | --- |
| Agent 接入与在线评测 | 独立 FAQ Agent 调用火山方舟。HTTP 批量执行两题，收到 SSE 终态和两条完整的 Trial Trace。独立在线调用触发抽评、P95 告警及 Bad Case 候选。修复子 Span 提前到达导致过早抽评的问题。 | Run `a8b1ab5bd4e44ae6b0605d404b8b74af`、在线评测 `11e42688ae544d7e86240475825277ac`、Trace `c683b698e748476dab935ad2a4073395` |
| Evaluator 中心 | 创建、编辑、冻结发布。离线与在线均选用已发布的版本。验证确定性 Grader、方舟文本 Judge、自动结果保留、在线人工复核和校准。 | Judge Run `bf7786d94acb4cc0805f6c89ff84cd8f` 返回 pass，并引用 `output.message` |
| 报告、归因与双闭环 | Chrome 核对 Pass@k、Pass^k、原始 Trace 和审核入口。真实豆包样本关联失败归因，确认后的候选通过 Case 审核。用同一批 ExecutionRecord 与 Trace 快照试评修订的 Rubric，经测试评审员审核后发布，再对同一在线 Trace 抽评。Agent 版本迭代通过独立 HTTP Mock 验证固定标准、相同环境、回归对比和人工审核。 | Case `4d52d9e95c6a4fffb6a5572a409af122`、迭代 `f1bfc36ea2014f1aad7f2f74d76f5aaa`、重评分 Run `cb6be03e4b874e8b9ad58d1bb2c098b4` |
| 基础设施与执行中心 | FastAPI、Docker Compose、PostgreSQL 16、Alembic 和本地工作台卷完成运行验证。独立执行与评分 Worker 通过并发、超时和失败隔离测试。强制中断后仍在队列中的任务恢复，已领取任务标记为中断，外部 POST 始终为一次。 | Compose 重建后报告、执行记录、Trace 和在线评分的四份响应 SHA-256 一致。历史副本中 4 份报告和 4 份执行记录均可读，文件内容与来源相同。 |

本轮真实在线样本先因正文未复述出处标识而失败。评审按测试场景约定查验结构化 `source_id`，加入固定校准集并修订出处检查。该校准样本的人机一致从 0/1 到 1/1，两个测试评审员各自保留独立结论。这一组回归用于验证流程和证据关联。

火山方舟 `doubao-seed-2-1-lite-260915` 返回 4 次 HTTP 200，其中离线 Agent 2 次、在线 Agent 1 次、独立 Judge 1 次。用量为输入 674 tokens、输出 150 tokens，按公示价格估算 0.0009442 元。请求预算估算上限 0.0167392 元，自动重试 0 次。实际扣费以火山方舟账单为准。 [模型价格](https://docs.volcengine.com/docs/ark/model-pricing?lang=zh)

## 本地复现

工作台需要 Python 3.10 或更新版本。以下命令创建一个独立验收数据目录。

```powershell
python -m pip install -r requirements.txt
python -m pip install ./sdk/python
python examples/seven_dimensions/server.py --port 8765 --project-b-data reports/stage2-demo
```

使用 PostgreSQL 时，在本机 `.env` 设置 `PROJECT_B_POSTGRES_PASSWORD`，执行 `docker compose up -d --build --wait`。Compose 先运行 Alembic，随后启动 API。Trace 和在线评测写入 PostgreSQL，Agent、Case、Evaluator、Job、离线执行记录和报告保存至工作台卷。 `/health/live` 与 `/health/ready` 提供响应和依赖检查。

1. 使用现有接入 Skill 和 SDK，启动独立 FAQ Agent。在已获准的方舟模型端点配置模型地址、模型名及凭据。在工作台注册 Agent 并发布 FAQ 套题。 [接入说明](../examples/external_agents/README.md)
2. 发起包含两道 FAQ 的 HTTP 离线 Run。在报告中核对 Run、Trial、Case 和 SDK Span，再用直接 HTTP 调用生成线上样本。用含确定性检查的已发布 Evaluator 配置在线抽样，并在监控中核对实际 Tool、LLM 调用和告警。 [在线评测配置](online-evaluation-monitoring-verification.md)
3. 通过失败 Rubric 打开 Trace、确认归因、回流 Case。由评测员提交复核并加入校准集。派生草稿、试评分并绑定同一执行记录的比较结果，然后审核并发布。 [报告和归因](report-attribution-mvp.md) · [Evaluator](evaluator-center.md) · [迭代中心](iteration-center.md)
4. 进行 Agent 版本回归时，对两个配置版本使用同一明确的执行环境标识、评测集与评分标准，分别独立发起 HTTP Run，再在迭代中心比较并审核。

## 自动化及浏览器记录

```powershell
python -m unittest discover -s tests -v
python -m unittest examples.external_agents.test_reference_agent -v
node tests/test_external_ui.mjs reports/stage2-external-browser
node tests/test_online_ui.mjs reports/stage2-online-browser
Push-Location sdk/python
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -v
Pop-Location
```

合并版通过 84 项工作台测试、28 项 SDK 测试和 6 项参考 Agent 测试。Chrome 回归覆盖同步和异步 HTTP、Case 发布、证据下钻、在线复核、告警、巡检与重启，移动视口为 390 px。使用独立数据目录验证 Compose 重启与历史兼容。

## 尚待验证

生产业务流量、真实 Agent 新版本的同标准回归、图像 Judge 和云端账单均待独立验证。当前在线抽评采用确定性 Grader，真实方舟 Judge 通过离线入口验证。部署采用单实例和小规模队列。
