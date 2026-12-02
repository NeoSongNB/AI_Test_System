# AI_Test_System · Agent 评测工作台

项目 B 第一阶段提供独立的内部评测引擎。用户创建测试集及 Case，选择 Fixture 或导入已有执行记录，运行确定性断言和可选 LLM Judge，然后查看七维报告、比较历史或重新评分。新数据目录为空。

## 启动

使用 Python 3.10 或更高版本。后端依赖 Python 标准库，工作台使用原生 HTML、CSS 和 JavaScript。两者共用一个本地端口。

```powershell
python examples/seven_dimensions/server.py
```

打开 [本地工作台](http://127.0.0.1:8765/)。默认数据目录为 Git 忽略的 reports/project_b。使用 --project-b-data 指定隔离目录，使用 --port 指定端口。

## 使用流程

1. 在「测试集管理」创建 Case，填写输入或多轮 turns、expected 和 checks。创建测试集时引用 Case ID，也可以导入含内嵌 Case 的测试集 JSON。
2. 在「发起评测」选择数据来源、重复次数与 Judge 配置。Fixture 可按 Case 提交模板，导入模式按 Case 和 repeat_index 提交每次实际记录。
3. 在运行详情查看单次或重复执行、七维统计、规则与裁判判定、证据引用。报告可下载 JSON 或独立打开 HTML。
4. 从历史选择两次运行比较。重新评分会复用已保存的执行记录，并生成独立的新报告。

Judge 默认关闭。启用后，默认裁判为火山方舟的 doubao-seed-2-1-lite-260915。将凭据写入本机 .env 的 PROJECT_B_JUDGE_API_KEY。文本检查传入文本证据，图片检查通过 image_refs 指定执行记录中的图片证据。Judge 超时或证据无效时保留 unknown。

## 验证和演示

```powershell
python -m unittest discover -s tests -v
python tests/test_phase1.py --demo reports/phase1-demo
```

演示导出 Fixture、导入记录和重评分三套 JSON/HTML 报告及评分对比。Fixture 使用虚构数据和回环地址上的裁判替身，演示数据写在隔离目录。

[后端架构与工作流](docs/backend-architecture.md) · [API 契约](docs/api-contract.md) · [核心数据结构](docs/data-model.md) · [第一阶段验收记录](docs/phase1-verification.md)
