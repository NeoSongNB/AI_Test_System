# 可选模型驱动外部 Agent 接入路径

本目录是独立于 Project B 执行服务的参考 Agent，而不是评测平台内置的评分或 Mock。它读取虚构校园 FAQ 的本地检索工具结果，由用户明确配置的模型生成回复，使用已存在的 Python Trace SDK 上报 Agent、Skill、Tool 和 LLM 的实际调用轨迹。缺模型时启动失败，模型调用失败时返回 HTTP 502；没有模拟答案兜底。

**交付边界：** 下面的真实模型联调必须由操作者提供已授权且网络可达的模型服务。仓库不包含真实凭据、默认付费模型调用或预先构造的成功结果。示例本身不是对第三方开源 Agent 已验收的声明；也不代表真实生产流量验收。

## 运行准备

使用 Python 3.10+，在仓库根目录执行：

```bash
python -m pip install -r requirements.txt
python -m pip install ./sdk/python
```

分别启动两个进程（默认仅监听回环，适合本地验收）。工作台进程使用自己的环境变量，Agent 进程使用自己的环境变量。两边注入同一个专用 Collector 密钥。以下步骤以 shell 说明，不要把密钥填入 Git、注册 JSON、日志或共享页面。

### 1. 工作台进程

在本机环境注入 `PROJECT_B_TRACE_REFERENCE_FAQ_KEY`（独立生成的随机密钥），然后：

```bash
export PROJECT_B_TRACE_KEY_REFS='{"reference-faq-agent":"PROJECT_B_TRACE_REFERENCE_FAQ_KEY"}'
python examples/seven_dimensions/server.py --port 8765 --project-b-data reports/reference-agent
```

### 2. Agent 进程

设置：

- `PROJECT_B_EXAMPLE_MODEL_ENDPOINT`：确实已经部署和获准调用的模型完整 Chat Completions URL，末尾为 `/chat/completions`。没有默认地址；HTTP 仅支持本机回环，远程使用 HTTPS。
- `PROJECT_B_EXAMPLE_MODEL_NAME`：该服务实际支持的模型名。
- `PROJECT_B_EXAMPLE_MODEL_API_KEY`：若模型要求鉴权，则由安全运行环境注入；本地无鉴权服务可省略。
- `PROJECT_B_TRACE_ENDPOINT`：本机开发可设为 `http://127.0.0.1:8765/api/v1/traces`。
- `PROJECT_B_TRACE_API_KEY`：与工作台引用的专用 Collector 密钥值完全一致。
- `PROJECT_B_AGENT_ID`：可选，默认 `reference-faq-agent`；必须与注册 JSON 和工作台密钥映射一致。
- `PROJECT_B_AGENT_VERSION`：可选，默认 `1`；更改模型、工具或 Prompt 时更新实际版本标识。
- `PROJECT_B_EXAMPLE_CAPTURE_IO`：默认关闭 I/O 采集。只处理虚构示例文本且明确获准时，可设为 `1` 以便在线评分取得根 Span 的输入、输出。不要用真实个人数据或敏感业务输入试验。

```bash
python examples/external_agents/faq_agent.py --port 8788
```

此时 `GET http://127.0.0.1:8788/health` 只检查服务进程是否可用，不调用模型，也不证明模型可达。

### 3. 注册并启动离线评测

另开终端运行下面命令仅生成配置（不发起模型请求）：

```bash
python examples/external_agents/faq_agent.py --port 8788 --print-config
```

将实际 JSON 粘贴到工作台「Agent 管理 → 注册 Agent」，导入 [faq-suite.json](faq-suite.json)。在「开始评测」选择外部 Agent HTTP、该 Agent 与测试集版本，执行包含图书馆及 IT 服务台的两道 Case，保持额外的 Judge 关闭。该 Suite 只检查实际业务返回字段和检索来源，不证明语义质量或真实世界任务完成。

操作者确认允许真实模型调用后才点击开始。若服务可达，应观察：实际模型输出 → HTTP 结果映射 → Run/Trial 关联 → Agent 根 Span、FAQ Skill 及其 Tool/LLM 子 Span → 评测报告证据。若模型或 Collector 不可达，记录相应失败或未知，不应手动补造记录。

### 4. 验证在线采集

在上述示例获准调用实际模型的情况下，直接请求一次 Agent，而非平台发起 Run：

```bash
curl -X POST http://127.0.0.1:8788/api/answer \
  -H 'Content-Type: application/json' \
  -d '{"message":"请问图书馆周三几点开放？","topic":"library"}'
```

直接调用被示例标记为 `metadata.traffic_source=online`；不要带 Run/Trial/Trace 调度关联头。在线监控应出现一条新的独立 Trace、Agent、模型、Skill 和 Tool 调用状态、时延和模型确实提供的 Token。缺少 Token 或成本数据时保持未知。真实业务任务完成率不能由 Trace 成功代替。

要验证在线抽评，在 Case 中心发布与待采集输出匹配的评测集，并在「在线评测与监控」建立针对所注册 Agent、任务类型 `reference-faq` 的抽样策略，选择已发布声明式检查。若未开启根 I/O 采集，对依赖输出的判定可能为 unknown。该示例的离线及在线请求均是受控试验，不是实际生产用户流量。

## 自动化烟雾检查

```bash
python -m unittest -v examples.external_agents.test_reference_agent
```

也可不安装 SDK，设置 `PYTHONPATH=sdk/python/src` 后执行。它使用本地 Mock Collector 和仅在测试中注入的 FakeModel，不调用任何真实模型。完整工作台依赖未安装时，Suite/注册契约校验跳过，其余协议与故障测试仍可执行。真实 Provider、正式 Collector 与网页联调需按上述流程另行验收。

## 接入自己的 Agent

参考 [Agent 接入 Skill](../../skills/project-b-agent-integration/SKILL.md)，以项目原有入口为准。不要复制示例中的 FAQ 业务逻辑，也不要改变 Agent 运行方式、凭据或授权边界来使评测通过。
