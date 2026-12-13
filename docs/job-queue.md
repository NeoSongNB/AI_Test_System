# 轻量离线评测 Job 队列

本轮以本地单服务业务闭环为目标。既有 PostgreSQL Trace 与在线评测仓储不变，离线 Run 及 Job 仍持久化在工作台数据卷，不为队列额外引入 Redis 或 Celery。

## 调用流程

1. `Backend.start()` / `Backend.rescore()` 验证 Suite、记录、Agent 版本及评分配置。
2. `Backend.begin()` 原子提交包含 `job.json`、`status.json` 和输入快照的 Run 目录，立即返回 202 + Run ID。
3. `RunQueue.claim()` 按提交时间领取，先写入 running 与 started_at，再交给调度线程。
4. 外部模式由执行 Worker 调用原有 `execute_case()` 和 Agent Adapter；Fixture / 已有记录直接进入评测。
5. 评分 Worker 调用 `Backend.score_case()`，评测逐题写入记录、Trace 证据链接与 SSE 进度。
6. 原有报告构建完成后写入 completed，前端及巡检沿用现有查询和 SSE 接口。

## 调度

- 一个应用进程；独占数据目录写锁保护调度及落盘。最多两个已领取的 Run，执行与评分各一个 Worker，提供阶段交错与小规模并发。
- 最多 64 个等待中的 Run，按创建时间领取；超出上限返回原有 `RUN_BUSY`，相同幂等键在未接单时可以重试。
- `POST /api/v1/runs/{run_id}/cancel` 以同一把调度锁取消尚未领取的 Run。取消后立即释放队列名额，保留原提交回执，向 SSE 写入 `run.cancelled`。取消已领取的 Run 要显式提交 `{"allow_running": true}`。服务返回 202 并写入 `run.cancellation_requested`，完成当前 Trial 后停止调度，保留已落盘的证据和结果。外部 Agent 正在处理的请求会继续执行。
- 单个 Run 中 Trial 按原先顺序执行；不同 Run 的执行与评分可交错。保持已冻结的 Suite、Case 和 Agent 版本，不重做 HTTP 适配器。
- API 及历史目录格式兼容。job.json 保存格式版本及外部执行计划，其他模式直接读取 records.json。首个阶段 Worker 拿到执行槽才登记 `trial.started`。Run 在等待 Worker 时收到取消请求，该轮不会登记 Trace、调用外部 Agent 或开始评分。终态 SSE 游标已读完时，服务返回 204 停止重连。

## 中断与恢复

- 从未领取的 Job（queued，started_at 为空且包含 job.json）可在进程重启后再次领取；恢复时重新读取原 Agent 配置版本、环境变量凭据、Judge 配置并核对冻结快照。无法恢复时标记 JOB_CONTEXT_UNAVAILABLE。
- 领取先写入 running，后调用外部 Agent。已经领取的 Job 重启后变为 failed / INTERRUPTED，已有取消请求的 Run 恢复为 cancelled。两者均保留幂等回执、已完成 Case 和已落盘的执行记录及异步任务 ID，且均不会自动重放外部请求。
- 优雅关闭不再领取等待中的 Job，等待已领取任务完成；尚未领取的 Job 留待重启。旧版没有 job.json 的未终止运行沿用中断标记。
- 本方案面向正常文件系统上的进程重启，不宣称断电级事务恢复或跨主机调度。

## 验证范围与暂缓

`python -m unittest discover -s tests -p test_run_jobs.py -v` 覆盖 FIFO、未领取任务重启恢复、已领取/旧任务中断保护、两种 Worker 独立执行。原 API 级忙碌测试改为队列接单、幂等与队列满后重试；完整 API/HTTP/SDK/数据库联调待后续统一验收。

后续任务包含多进程租约及心跳、已开始的异步任务续跑、单独取消或恢复 Trial、大规模并发配额、PostgreSQL 离线业务迁移、S3 与多租户权限。
