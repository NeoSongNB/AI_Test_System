# AI_Test_System · Agent 评测工作台

项目 B 提供本地套题管理、基于执行记录的七维评测和规则回归。新数据目录没有预置套题、用例、运行或规则版本。

## 快速开始

需要 Python 3.10 或更高版本。后端使用 Python 标准库，前端使用原生 HTML、CSS 和 JavaScript，共用一个本地监听端口。

```powershell
python examples/seven_dimensions/server.py
python -m unittest discover -s tests -v
```

打开 [本地工作台](http://127.0.0.1:8765/)。数据默认保存在 Git 忽略的 `reports/project_b/`，可用 `--project-b-data 路径` 指定独立目录，用 `--port 端口` 指定端口。

## 评测流程

1. 在工作台导入自己的套题 JSON，或调用 `POST /api/v1/suites`。套题由 ID 和版本标识，每道用例有独立输入与检查标准。
2. 按用例准备执行记录。通过工作台的「导入基线记录」或 `POST /api/v1/runs` 提交，运行器按检查项生成七维结果、证据引用及 JSON/HTML 报告。
3. 可从基线失败项创建候选规则。提交使用候选规则的独立执行记录后，对比同一套题的基线与候选。回归门槛通过后，可人工确认启用。
4. 运行历史、报告和规则版本保存在本地，服务重启后仍可查询。重启中断的任务会标记为失败，已保存的用例结果可继续查看。

## LLM Judge

确定性检查默认可在本地运行。需要语义裁判时，将 `.env.example` 复制为本地 `.env`，按需配置裁判端点与模型，并在运行请求中设置 `"judge_profile": "llm"`。裁判针对含 `online_judgment` 检查且提供有效答复的用例，向配置的 Chat Completions 端点发出一次请求。没有可核对证据时，评分保留为 `unknown`。自动化测试使用本地替身。

完整的套题字段、执行记录、检查项、API 和存储说明见 [后端架构文档](docs/backend-architecture.md)。
