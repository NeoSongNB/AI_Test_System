
"""JSON summaries and self-contained HTML reports."""

import json
from collections import Counter
from html import escape

from .checks import DIMENSIONS, STATUSES


def build_report(status, rows):
    dimensions = {}
    for dimension in DIMENSIONS:
        counts = Counter(row["dimensions"][dimension] for row in rows)
        dimensions[dimension] = {state: counts[state] for state in STATUSES}
    checks = Counter(check["status"] for row in rows for check in row["checks"])
    decided = checks["pass"] + checks["fail"]
    applicable = decided + checks["unknown"]
    summary = {
        "dimensions": dimensions,
        "checks": {state: checks[state] for state in STATUSES},
        "pass_rate": checks["pass"] / decided if decided else None,
        "decidable_coverage": decided / applicable if applicable else None,
    }
    return {**status, "summary": summary, "cases": rows}


def render_report(report):
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
             "<title>项目 B 评测报告</title>",
             "<style>body{font:16px system-ui;max-width:76rem;margin:2rem auto;padding:0 1rem}"
             "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:.45rem}"
             "pre{white-space:pre-wrap;overflow-wrap:anywhere}section{margin:2rem 0}</style>",
             "<h1>项目 B 评测报告</h1>",
             f"<p>套题 {escape(report['suite_id'])} · {escape(report['mode'])} · "
             f"规则 {escape(report['rule_version_id'])} · {escape(report['run_id'])}</p>"]
    parts.append("<table><thead><tr><th>维度</th><th>失败</th><th>缺证据</th><th>通过</th>"
                 "<th>不适用</th></tr></thead><tbody>")
    for dimension, counts in report["summary"]["dimensions"].items():
        cells = "".join(f"<td>{counts[state]}</td>" for state in STATUSES)
        parts.append(f"<tr><th>{escape(dimension)}</th>{cells}</tr>")
    parts.append("</tbody></table>")
    for row in report["cases"]:
        parts.append(f"<section><h2>{escape(row['case_id'])}</h2><ul>")
        for check in row["checks"]:
            refs = ", ".join(check["evidence_refs"])
            parts.append(f"<li><b>{escape(check['check_id'])} · {escape(check['status'])}</b>"
                         f" {escape(check['reason'])} <small>{escape(refs)}</small></li>")
        evidence = {key: row[key] for key in ("source_task_id", "output", "trace", "metrics", "artifacts", "error")}
        parts.append("</ul><details><summary>执行证据</summary><pre>"
                     + escape(json.dumps(evidence, ensure_ascii=False, indent=2)) + "</pre></details></section>")
    return "\n".join(parts) + "\n</html>\n"
