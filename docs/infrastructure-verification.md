# 项目 B 基础设施验收记录

日期 2026-12-09。本轮基于 `3bf1a6c`，交付 FastAPI、Trace 与在线评测 PostgreSQL 存储、历史迁移和 SSE。完整 P0 仍在实施。

## 已实施并通过验证

| 项目 | 实测结果 |
| --- | --- |
| FastAPI 与 Uvicorn | 本地命令、工作台静态资源、原有 `/api/v1` 和 SDK v1 上报可用。保留协议错误码并带请求标识。SDK 大请求拒绝在 Windows 连续 8 次通过。 |
| PostgreSQL | Alembic 在 PostgreSQL 16 隔离库创建中心表。同步 HTTP、异步 HTTP、SDK 上报、快照和下钻通过 Chrome。在线抽样、评分、异常、巡检和候选审核通过 Chrome。 |
| 数据迁移 | 先预检，再备份并导入。购物和 Trace 浏览器数据导入 154 条，重复预检新增 0 条。另用带在线业务数据的隔离工作台迁入 54 条 Trace 相关记录和 12 条在线记录，逐表复核匹配。 |
| SSE | 客户端断开后携游标连接，收到连续事件并保持最终计数。工作台重启后仍可补发终态。游标过期返回完整状态，前端可切换为状态轮询。 |
| Compose | 实际构建并启动 API、独立 Alembic 迁移容器、PostgreSQL。两个服务通过健康检查。API 容器重启后，可读同一 Run 报告并补发终态。由于 Docker Hub 的认证端点超时，验收使用同一 Python 官方镜像的 ECR Public 镜像地址，通过 `PROJECT_B_PYTHON_IMAGE` 设置。 |
| 本地工作台 | 8765 工作台使用原数据目录重新启动，首页、就绪检查和历史报告返回成功，历史列表包含原有 4 条。 |

### 自动化与浏览器

- `python -m unittest discover -s tests`，67 项通过。包括真进程终止、重启、SSE 断线补发。
- 在 `sdk/python` 设置 `PYTHONPATH=src` 后执行 `python -m unittest discover -s tests`，28 项通过。
- `node tests/test_external_ui.mjs reports/infra-pg-sse-browser-2`，同步 6 道、异步 6 道共 12 次 Trial，覆盖 Case 发布、SDK 上报和 Trace 下钻。重启后报告校验值一致。同步 Run 为 `2e613544507e4c819590f8a4935d80ca`，异步 Run 为 `7cb77e488e2c4fa2a739b3f4593cf055`。
- `node tests/test_online_ui.mjs reports/infra-pg-online-browser`，通过 PostgreSQL 验证在线采样、评分、告警、候选审批、SDK 证据、巡检和重启。390 px 页面未出现横向溢出。
- Compose 中录入一条 ExecutionRecord 并生成报告，重启后报告 SHA-256 与重启前一致。Run 为 `d5dd96107b95470cacc95900891763d7`。
- 验收只用本地 Fixture、Mock HTTP Agent 和 Mock 模型端点。真实模型和付费 Judge 调用为 0。

### 实际故障恢复

自动化用例等待本地 Mock 已收到在途 HTTP 请求，再终止工作台进程并重新启动。重启后，已完成报告内容一致，使用原幂等键获得同一 Run，未完成 Run 为 `failed / INTERRUPTED`，SSE 返回 `run.failed`，Mock 实际共收到一次 POST。

在隔离 PostgreSQL 16 容器实际执行 `pg_dump -Fc`，并通过 `pg_restore --exit-on-error` 恢复到新库。恢复库有 23 个 Trace，迁移预检逐表匹配此前导入的 154 条记录。

自管 PostgreSQL 可用以下流程核验备份。整套平台的历史需同时备份停写后的工作台卷。

```sh
pg_dump --format=custom --file=project-b.dump "$PROJECT_B_PG_DATABASE"
pg_restore --exit-on-error --dbname="$PROJECT_B_RESTORE_DATABASE" project-b.dump
```

### 性能测试

`python tests/benchmark_trace_pagination.py --rows 50000 --samples 100 --offset 500`。在隔离 PostgreSQL 中建临时表，使用与 Trace API 相同的过滤及列表查询，基准事务结束后回滚。

| 总 Trace | 指定 Agent 记录 | 分页 | P50 | P95 |
| ---: | ---: | --- | ---: | ---: |
| 50,000 | 10,000 | offset 500，limit 20 | 3.030 ms | 3.673 ms |

P95 包含精确总数查询、取页、结果投影。一次 `EXPLAIN (ANALYZE, BUFFERS)` 显示索引扫描命中 Agent 与创建时间索引，分页读取 520 行以返回 20 行，计划执行 0.186 ms，读取 59 个本地缓冲块、命中 1 个。该项测量限于数据库客户端，API 网络、Worker 混合负载和生产容量需另行测试。

## 已实施但验证范围有限

- SSE 实测覆盖正常推送、断线、无效和过期游标、进程重启后的补发。长连接在多实例、外部代理和高并发场景仍需验证。
- 中心 PostgreSQL 使用事务级锁维持读改写语义。已验证单 API 实例和真实数据库，锁竞争、长时间负载和生产数据库故障切换仍待测。
- 迁移工具已验证成功、重复导入和实际备份恢复。现有 JSON 目录继续作为离线业务数据源。

## 待实施和待验收

- P0 核心剩余项包括 Agent、Case、Run、ExecutionRecord 和报告的 PostgreSQL 迁移，Job 队列及 `SKIP LOCKED`，Execution 与 Evaluation Worker，自身租约、心跳、fencing、并发配额、取消、单 Trial 复跑、异步外部任务恢复。在线巡检及评分仍由现有调度路径处理。
- 私有 S3 产物索引、授权下载及清理，以及用户、项目级权限、面向正式部署的外部 Agent 策略和统一隐私处理，需随完整 P0 补齐。
- 10／50 并发 Trial、100 条任务积压、混合在线负载和多 Worker 压测需在持久化调度完成后执行。Worker 异常自动续跑及隔离鉴权仍待验证。
- P1 指标接口、平台级结构化日志、生命周期预览与审计留待 P0 完成后实施。当前就绪检查覆盖应用和所选 PostgreSQL，后续加入对象存储就绪检查。
