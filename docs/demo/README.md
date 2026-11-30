# 图文 Mock 验收记录

同一版套题包含来源题、参数不同的保护题和审核流程题。三次运行的环境均为 `mock-article-writer-1-docs-1`。

| 运行 | 规则 | 来源题结果 | 查看 |
| --- | --- | --- | --- |
| 基线 | `article-v1` | 输出 12 小时，手册为 8 小时 | [JSON 报告](baseline-report.json) · [HTML 报告](baseline-report.html) · [提交文件](baseline-submission.json) |
| 候选 | `article-v2` | 输出 8 小时，保护题与审核流程通过 | [JSON 报告](candidate-report.json) · [HTML 报告](candidate-report.html) · [提交文件](candidate-submission.json) |
| 启用后复跑 | `article-v2` | 下一次运行使用已启用规则并通过 | [JSON 报告](following-report.json) · [HTML 报告](following-report.html) · [提交文件](following-submission.json) |

[运行 ID 与结果](demo-summary.json) · [回归判定](comparison.json) · [启用回执](activation.json)

在仓库根目录运行 `python -B -m project_b.demo` 可生成一组新的 Mock 验收记录。候选与启用后提交文件引用 `article-v2`，需要在工作台中先建立相应版本才能导入。
