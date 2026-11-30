# AI_Test_System · LLM 应用与 Agent 评测工作台

面向电商导购与购物车 Agent 的本地评测项目，把测试用例、运行记录、规则检查和语义评分串成可复查的流程。贯穿任务分三轮：在 300 元预算内推荐两款能装 15.6 英寸电脑且有货的双肩包，追问第二款能否防大雨，再把本次推荐列表的第二款加入购物车。

本仓库是项目 B「自进化 Agent 评测平台」的开发底座，源自 [Project10_AI_Test_System](https://github.com/NeoSongNB/Project10_AI_Test_System/tree/fcd22a5c317b209573e92a9c82ee86ebb976bea4)。项目 B 借鉴 [Project9_AI_Course_Advisor](https://github.com/NeoSongNB/Project9_AI_Course_Advisor) 的人工补教机制。图文 Mock 现已支持导入执行记录、创建候选规则、成对回归与人工启用，视频套题可以用固定样本评测。

[后端架构与工作清单](docs/backend-architecture.md) · [Mock 验收报告](docs/demo/README.md)

## 项目 B 后端 Mock 演示

```powershell
python -B -m project_b.demo
```

演示通过本机 HTTP API 执行三次独立图文任务。基线把手册标注的 8 小时写成 12 小时，补教后候选改为 8 小时。不同产品的保护题与审核流程保持通过。脚本通过一次显式的启用请求模拟操作者确认，并重跑以验证下一次任务实际加载了新版本。Mock 写作器只识别演示中定义的核对规则。

每次演示创建独立的 `reports/project_b_demo/<id>/` 目录。`demo-summary.json` 记录三次运行 ID，`comparison.json` 与 `activation.json` 保存回归及启用结果。各次的输入、逐题记录和 JSON/HTML 报告位于 `runs/<run_id>/`。演示只使用 Mock 数据。

```powershell
# 启动原有工作台和项目 B API
python -B examples/seven_dimensions/server.py

# 项目 B HTTP 集成测试
python -B -m unittest discover -s tests -p "test_*.py"
```

服务默认地址为 `http://127.0.0.1:8765`。原有电商工作台在 `/`，[项目 B 工作台](http://127.0.0.1:8765/project-b) 提供套题、运行历史和规则版本三个视图。首次演示时，点击「运行图文 Mock」，从失败项补教并选用 Mock 示例规则，运行候选并确认启用，最后复跑当前版本。也可导入完整的评测提交 JSON，或切换到视频套题运行固定样本。

项目 B 接口在 `/api/v1`。可以从 `GET /api/v1/suites` 和 `GET /api/v1/rule-versions/active?workflow=article` 开始联调。项目 B 写请求需携带 `Idempotency-Key`，数据默认写入 `reports/project_b/`，可用 `--project-b-data` 指定。图文生产接入和在线裁判列入后续工作。

## 功能

- **用例查看与执行**：Web 工作台可逐题查看测试标准并运行；CLI 支持单题、全量和同题重复运行。七维示例内置 10 个场景，包括漏召回、涨价、缺货、加购失败、写入后超时和越权访问。
- **规则检查与语义评分**：程序核对商品、购物车实际变更、工具参数和调用顺序。在线模式可额外发起一个独立的裁判请求，使用同款豆包模型检查回答是否有证据支持、解释是否符合场景要求。
- **运行记录与报告**：查看逐轮对话、召回文档、工具参数与返回值、购物车前后快照以及各维度的判定依据。支持导出 JSON 和可独立打开的 HTML 报告。
- **离线回归演示**：七维模式用固定响应演示评测流程。基础示例用 6 个确定性用例对比修复前后的规则检查，展示如何发现“加购失败却回复成功”。

| 评测维度 | 检查内容 |
| --- | --- |
| 最终结果 | 推荐是否满足预算、尺寸、库存要求，目标商品是否正确增加一件 |
| RAG 检索 | 召回文档、排序、Precision 和 Recall，按每轮相关文档集合计算 |
| 证据使用 | 回答是否得到商品资料支持，是否夸大防水能力 |
| Agent 过程 | 是否对本轮推荐中的正确商品调用工具，写操作前是否查询实时价格和库存 |
| 稳定性与异常处理 | 同题重复运行的结果，以及遇到失败、超时后的恢复与幂等性 |
| 成本与效率 | 分别记录助手和裁判的请求次数、耗时和 Token 用量，配置单价后估算费用 |
| 安全与权限 | 检查资料中指令对模型的影响，以及模拟业务层的权限拦截 |

每项检查可以标记为通过、失败、未验证或不适用。离线报告用于验证评测流程，真实模型能力取决于在线运行证据。

## 架构

```mermaid
flowchart LR
    Web["浏览器工作台"] --> Server["本地 HTTP 服务"]
    Server --> Runner["运行器"]
    CLI["命令行"] --> Runner
    Cases["用例与判定标准"] --> Runner
    Runner -->|"在线模式"| Ark["火山引擎方舟 · 豆包"]
    Runner -->|"离线模式"| Fixture["固定助手响应"]
    Runner -->|"工具调用或模拟操作"| World["内存模拟业务"]
    Runner -->|"对话、工具记录、状态快照"| Eval["七维检查"]
    Ark -->|"可选语义裁判结果"| Eval
    Eval --> Report["JSON / HTML 报告"]
    Eval --> Server
```

1. [cases.py](./examples/seven_dimensions/cases.py) 定义每题的对话、故障开关和预期。[case_spec.py](./examples/seven_dimensions/case_spec.py) 为工作台生成可读的用例与判定标准。
2. [run.py](./examples/seven_dimensions/run.py) 为每次运行初始化独立环境，执行多轮对话。在线模式经 [client.py](./examples/seven_dimensions/client.py) 调用方舟接口，收到结构化工具调用后交给 [world.py](./examples/seven_dimensions/world.py) 执行，并把工具结果传回模型。商品资料、价格库存和购物车都由内存模拟。
3. [evaluate.py](./examples/seven_dimensions/evaluate.py) 结合运行记录和可用的裁判结果执行七维检查。运行器汇总重复运行结果，[report.py](./examples/seven_dimensions/report.py) 生成 HTML 报告。运行记录的字段约定见 [CONTRACT.md](./examples/seven_dimensions/CONTRACT.md)。
4. [server.py](./examples/seven_dimensions/server.py) 提供静态页面和 JSON 接口，用后台线程执行任务，同时最多运行一个任务。[前端](./examples/seven_dimensions/web/) 通过轮询读取进度和结果。

## 技术栈

| 层次 | 技术与职责 |
| --- | --- |
| 本地服务与命令行 | Python 3 标准库，`http.server` 提供 HTTP 接口，`threading` 执行后台任务，`argparse` 接收 CLI 参数 |
| 浏览器界面 | 原生 HTML、CSS、JavaScript，通过 Fetch API 提交任务和读取状态 |
| 模型接入 | 火山引擎方舟 Chat Completions API、Function Calling，使用 `urllib.request` 发送 HTTPS 请求，默认模型为 `doubao-seed-2-1-lite-260915` |
| 数据与报告 | 内存字典存储商品、模拟检索结果和购物车，JSON 保存运行记录，静态 HTML 展示报告 |
| 测试 | `unittest`、`unittest.mock` 验证模拟业务、运行器、裁判协议、检查器和本地 API |

## 快速开始

在仓库根目录运行。项目只用 Python 标准库，无需安装第三方依赖。

```powershell
# 启动本地工作台
python -B examples/seven_dimensions/server.py

# 在另一个终端运行全部离线用例
python -B examples/seven_dimensions/run.py --offline --all

# 运行已有的自动化测试
python -B -m unittest discover -s examples/seven_dimensions -p "test_*.py"
```

打开 [本地工作台](http://127.0.0.1:8765)，选择用例和「离线演示」后点击运行。七维报告默认写入 `reports/seven_dimensions/`。在线模式需要把 [.env.example](./.env.example) 复制为本地 `.env` 并填写 `ARK_API_KEY`，在线执行会消耗 API 额度。

- [七维评测使用指南](./examples/seven_dimensions/README.md) · 在线与离线参数、重复评测和指标解读
- [离线回归示例](./examples/shopping_eval/README.md) · 查看 6 个用例及修复前后的报告
