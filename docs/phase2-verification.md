# 项目 B 第二阶段验收记录

2026-12-02，在 Windows 本机运行 Python 3.13、Node.js 22 和 Chrome。第二阶段使用独立 HTTP Mock，Judge 关闭。

## 实际执行命令

```powershell
python -W error::ResourceWarning -m unittest discover -s tests -v
node --check examples/seven_dimensions/web/project-b/app.js
node --check tests/test_external_ui.mjs
node tests/test_external_ui.mjs reports/phase2-acceptance
git diff --check
```

38 项 Python 自动化测试通过，其中 27 项为第一阶段回归，11 项覆盖外部 HTTP 流程。HTTP 验证包含配置版本与幂等、不同字段映射、会话和重复次数隔离、异步状态映射、任务 ID 持久化、限流与超时、GET 有限重试、POST 单次提交、响应体限制、可选证据与脱敏。

## Chrome 工作台验收

测试脚本为项目 B 和 Mock Agent 分别启动独立进程。通过工作台注册同步与异步 Agent，创建并查看同步配置 v2，随后选择冻结的 v1 发起评测。套题通过页面上传，复用 Project 10 六道购物题的 Case ID、输入和 expected。测试核对了原始评分器的七项业务标准、七维报告的适用维度、证据详情、购物车快照和任务进度。

| 模式 | Run ID | 购物用例 | 执行次数 | 检查 |
| --- | --- | ---: | ---: | --- |
| 同步 HTTP，Agent v1 | `df68e5bece3141eb9875195121a04074` | 6 | 6 | 57 通过、0 失败、0 证据不足 |
| 异步 HTTP，Agent v1 | `d1d7e5af66ac4c06a882cba3fbff3c82` | 6 | 12 | 114 通过、0 失败、0 证据不足 |

两次均为购物 Suite 运行。异步运行持久化了 12 个不同的外部任务 ID。实际生成的报告位于本机 `reports/phase2-acceptance` 下的 `shopping-sync.json`、`shopping-sync.html`、`shopping-async.json` 和 `shopping-async.html`。再次执行浏览器验收时传入一个新输出目录。可用 `PROJECT_B_TEST_PYTHON` 和 `PROJECT_B_TEST_CHROME` 指定各自程序路径。

## 重启和历史

- 重启验收实例并继续使用同一数据目录。Chrome 从运行历史重新打开两次评测，磁盘上的两份 JSON、两份 HTML 和两组 ExecutionRecord 的 SHA-256 与重启前一致。
- 默认服务 8765 在排队与执行数量均为 0 时重启。页面、静态资源和 Agent、Suite、Case、Run 列表接口均返回 200。第一阶段历史 `e8f1687802324ea7889b37f613ef6171` 的 JSON 与 HTML 均返回 200，JSON 文件哈希保持一致。

## 待联合验收

历史购物示例使用本地虚构商品和模拟购物车。项目资料尚未确认真实购物 Agent 的地址、接口与鉴权。真实 Agent 联调留待已确认的服务配置，本次真实模型调用为 0。
