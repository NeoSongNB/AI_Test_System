# AI_Test_System · LLM 应用与 Agent 评测工作台

面向电商导购与购物车 Agent 的本地评测项目，把测试用例、运行记录、规则检查和语义评分串成可复查的流程。贯穿任务分三轮：在 300 元预算内推荐两款能装 15.6 英寸电脑且有货的双肩包，追问第二款能否防大雨，再把本次推荐列表的第二款加入购物车。

本仓库是项目 B「自进化 Agent 评测平台」的开发底座，源自 [Project10_AI_Test_System](https://github.com/NeoSongNB/Project10_AI_Test_System/tree/fcd22a5c317b209573e92a9c82ee86ebb976bea4)。当前可运行电商导购评测与离线回归示例。后续将借鉴 [Project9_AI_Course_Advisor](https://github.com/NeoSongNB/Project9_AI_Course_Advisor) 的人工补教机制，接入视频与图文 Agent 的执行记录，增加候选规则、成对回归和人工启用。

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
