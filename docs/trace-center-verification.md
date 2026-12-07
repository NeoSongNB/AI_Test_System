# Trace 中心验证与复现

验证日期 2026-12-07。环境为 Windows、Python、Node.js、Chrome 和本地工作台。测试 Agent 只处理本地固定购物样本，Judge 关闭，模型调用为 0。

## 启动与复现

常规启动后打开 [Trace 中心](http://127.0.0.1:8765/#trace)。默认数据位于 reports/project_b，也可用 --project-b-data 指定其他目录。用于评测的正式 Collector 路径为 /api/v1/traces。上报前先配置平台侧的 Agent 专用密钥引用并注册 Agent。 [SDK 配置](../sdk/python/README.md#连接正式工作台)

```powershell
python examples/seven_dimensions/server.py
```

自动化示例会启动独立工作台、现有购物 Agent 和 SDK 购物 Demo，自动生成仅供本次进程使用的上报凭据。每次运行请选新的验证目录。

```powershell
python -m unittest discover -s tests -v
node tests/test_external_ui.mjs reports/trace-center-verification
```

单独回归 SDK 时从 SDK 根目录运行，源码路径仅对当前终端生效。

```powershell
Push-Location sdk/python
$env:PYTHONPATH = (Resolve-Path src).Path
python -m unittest discover -s tests -v
Pop-Location
```

浏览器脚本生成 summary.json、桌面列表与详情截图、下载后的 Trace JSON、报告以及隔离数据目录。真实 SDK 闭环可从 summary.json 的 sdk_trace_run_id 找到。SDK Demo 的业务入口经 SDK 记录 Agent、并发检索和库存工具、后续响应节点，其中库存工具故意返回异常，业务结果仍正常返回。评测标准中有一条故意失败的断言，可以直接点击「定位 Span」。

## 验收结果

| 检查 | 结果 |
| --- | --- |
| 工作台与正式 Collector 自动化 | 56 项通过，含最新主线的 Case 中心回归及 8 项 Trace 中心测试 |
| 独立 Python SDK | 28 项通过 |
| Collector v1 | 真 HTTP 接收、批次写入、重投、冲突整批回滚、子先父后、结束先到、循环及缺父、空 Trace、大小与结构限制、Agent 归属及重启恢复 |
| Runner / Evaluator | SDK 同步、异步、多轮、多 Case、repeat 隔离，HTTP 与 SDK 并存，SDK 被拒时业务终态正常，迟到证据不改历史报告，显式快照重评分 |
| 文件导入 | v1、旧事件数组、ExecutionRecord、平台导出格式，预览、重复检测、位置错误、显式确认关联；导入证据不进入评测快照 |
| Chrome | 注册 Agent、导入 Case、发起评测、真实 SDK 上报、失败 Rubric 定位字段、刷新恢复、展开折叠、重叠和串行时间段、组合筛选、分页、JSON 导出导入、390px 布局 |
| 进程重启 | 同一数据目录重新启动，复查既有购物、Case 中心 Run 和 SDK Trace。既有购物报告与执行记录的 SHA-256 一致 |

原型截图仅用于参考页面结构。功能验证使用工作台实际 API 和 SQLite。当前实测范围为本地回环部署。远程 HTTPS 上报入口、共享查询鉴权和分布式存储属于部署或后续扩展范围。
