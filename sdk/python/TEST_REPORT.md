# Python Agent SDK 验收报告

验证日期为 2026-12-06。SDK 测试使用通用函数、随机测试凭据和回环 HTTP 服务。真实 Agent 和模型调用均为 0。

| 检查 | 实测结果 |
| --- | --- |
| Python 3.12.16 SDK 自动化测试 | 28/28 通过 |
| Python 3.13.5 SDK 自动化测试 | 28/28 通过 |
| 项目 B 现有 Python 回归测试 | 43/43 通过 |
| 项目 B Chrome 回归 | 同步购物 6 题、异步购物 6 题 12 次执行通过。隔离实例重启后可重新打开两个报告，报告 SHA-256 一致 |
| 打包和独立安装 | 成功构建 `0.1.0` wheel 与源码包。从仓库外的 Python 3.12 虚拟环境用 pip 离线安装 wheel，验证无运行时依赖和 3 份随包 Schema |
| 已安装 SDK 示例 | 在线和评测两条 Trace 共成功上报 8 条记录，评测 Trace 关联指定 Run/Trial，收到 3 个 Span 和结束标记，Collector 标记完整 |
| 协议与语法 | 使用独立 JSON Schema 校验器校验实际 HTTP 请求和非法变体。另通过 Python 3.10 语法检查 |

SDK 测试覆盖同步、异步、嵌套、并发隔离、异常原样传播与取消，在线和离线关联，默认隐私保护、自定义过滤、不可序列化数据与截断，禁用和关闭行为，后台批量、容量限制、HTTP 鉴权、超时重试及重复请求。Collector 的测试额外覆盖结束标记早到、父 Span 晚到、缺失和循环、重复记录去重及冲突整批拒绝。

```powershell
# 在 sdk/python 目录
python -m pip install .
python -m unittest discover -s tests -v

# 在项目 B 仓库根目录
python -m unittest discover -s tests -v
node tests/test_external_ui.mjs reports/sdk-browser-verification
```

协议联调目标为本地 Mock Trace Collector。默认 8765 工作台的重启命令被环境策略拦截，已完成隔离工作台重启与回归。项目 B 生产 Collector、评测平台自动注入关联上下文、Python 3.10 实机测试和 PyPI 发布属于后续工作。
