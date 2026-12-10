"""JSON summaries and self-contained HTML reports."""

import json
import math
from collections import Counter, defaultdict
from html import escape
from urllib.parse import urlencode

from .checks import DIMENSIONS, STATUSES, combine
from .report_metrics import rates, distribution, task_metrics
from .explainability import (DIMENSION_INFO, METHOD_LABELS, STATUS_LABELS, context_for,
                             historical_context, project_attempt)


def metric_summary(values):
    observed = [value for value in values if value is not None]
    total = sum(observed) if observed and len(observed) == len(values) else None
    if isinstance(total, float) and not math.isfinite(total):
        total = None
    return {"observed": len(observed), "total": total,
            "min": min(observed) if observed else None, "max": max(observed) if observed else None}


def attempt_status(row):
    return row.get("case_status") or combine(row["dimensions"].values())


def repeat_summary(case_rows, source):
    result = []
    for case_id, attempts in case_rows.items():
        counts = distribution(attempt_status(row) for row in attempts)
        scores = [check.get("score") for row in attempts for check in row.get("judge_results", [])]
        result.append({"case_id": case_id, "attempts": len(attempts), "statuses": counts, **rates(counts),
                       "has_repeated_observations": len(attempts) > 1,
                       "scope": "fixture" if source == "fixture" else "observed_batch",
                       "elapsed_ms": metric_summary([row["metrics"].get("agent_elapsed_ms") for row in attempts]),
                       "judge_scores": metric_summary(scores)})
    return result


def build_report(status, rows, suite=None):
    dimensions = {dimension: distribution(row["dimensions"][dimension] for row in rows) for dimension in DIMENSIONS}
    checks = distribution(check["status"] for row in rows for check in row["checks"])
    case_rows = defaultdict(list)
    for row in rows:
        case_rows[row["case_id"]].append(row)
    cases = distribution(combine(attempt_status(row) for row in attempts) for attempts in case_rows.values())
    judge_calls = [check["usage"] for row in rows for check in row.get("judge_results", []) if "usage" in check]
    execution = Counter(row["execution"]["status"] for row in rows)
    observations = {key: sum(not row["observation"].get(key, False) for row in rows)
                    for key in ("input_output", "trace", "token_usage", "business_state", "cost")}
    summary = {
        "dimensions": dimensions,
        "checks": checks,
        "cases": cases,
        "total_cases": len(case_rows),
        "total_attempts": len(rows),
        "execution": {"completed": execution["completed"], "failed": execution["failed"],
                      "evaluation_errors": sum("evaluation_error" in row for row in rows)},
        **rates(checks),
        "check_pass_rate": rates(checks)["pass_rate"],
        "case_pass_rate": rates(cases)["pass_rate"],
        "case_decidable_coverage": rates(cases)["decidable_coverage"],
        "agent": {key: metric_summary([row["metrics"].get(key) for row in rows])
                  for key in ("agent_elapsed_ms", "agent_tokens", "agent_cost")},
        "judge": {"calls": len(judge_calls), **{key: metric_summary([call[key] for call in judge_calls])
                                                for key in ("elapsed_ms", "tokens", "cost")},
                  "currency": (status.get("judge_config") or {}).get("currency")},
        "unobservable_attempts": observations,
        "repeats": repeat_summary(case_rows, status.get("data_kind")),
        "task_metrics": task_metrics(status, rows),
        "failed_checks": [{"case_id": row["case_id"], "repeat_index": row["repeat_index"], "check_id": check["check_id"],
                           "reason": check["reason"]} for row in rows for check in row["checks"] if check["status"] == "fail"],
    }
    if status.get("agent"):
        summary["unobservable_attempts"]["artifacts"] = sum(not row["observation"].get("artifacts") for row in rows)
        summary["http_elapsed_ms"] = metric_summary([row["execution"].get("http_elapsed_ms") for row in rows])
    result = {**status, "summary": summary, "cases": rows}
    if suite is not None:
        if suite.get("evaluator_snapshot"):
            result["evaluator_snapshot"] = suite["evaluator_snapshot"]
        result.update(explanation_version="1", case_contexts={case["case_id"]: context_for(case)
                      for case in suite["cases"] if case["enabled"]})
    return result


def json_block(value):
    return "<pre>" + escape(json.dumps(value, ensure_ascii=False, indent=2)) + "</pre>"


def explanation_value(value, kind=None):
    if "exists" in value:
        return "存在" if value["exists"] else "已观测容器中不存在该字段"
    if value.get("kind") == "exists" and "value" in value:
        return "应该存在" if value["value"] else "应该不存在"
    if kind == "length" and "length" in value and value.get("state") == "observed":
        # The full original is retained in the record below.
        return f"实际长度 {value['length']}" + (json_block(value["value"]) if "value" in value else "")
    if "value" in value:
        return json_block(value["value"])
    if value.get("truncated"):
        return "<pre>" + escape(value["preview"]) + "…（完整值见原始记录）</pre>"
    if value.get("rubric"):
        return escape(value["rubric"])
    return {"unobserved": "未采集", "missing": "字段不存在", "not_applicable": "不适用",
            "not_required": "无单一预期值", "unavailable": "无法核实"}.get(value.get("state"), "未提供")


def render_report(report):
    summary = report["summary"]
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             "<title>项目 B 评测报告</title>",
             "<style>body{font:16px system-ui;max-width:76rem;margin:2rem auto;padding:0 1rem;color:#152536}"
             "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:.45rem}"
             "pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f5f7fa;padding:1rem}"
             "section{margin:2rem 0}summary{cursor:pointer}code{overflow-wrap:anywhere}</style>",
             "<h1>项目 B 评测报告</h1>",
             f"<p>{escape(report.get('suite_title', report['suite_id']))} v{escape(report['suite_version'])}"
             f" · {escape(report['mode'])} · <code>{escape(report['run_id'])}</code></p>"]
    if agent := report.get("agent"):
        parts.append(f"<p>Agent {escape(agent['name'])} v{escape(agent['config_version'])} · "
                     f"{escape(agent['adapter_type'])}</p>")
        elapsed = summary["http_elapsed_ms"]["total"]
        parts.append(f"<p>HTTP 总耗时 {elapsed if elapsed is not None else '—'} ms。</p>")
    if report.get("data_kind") == "fixture":
        parts.append("<p><strong>Fixture</strong> · 固定执行数据用于验证评测引擎。</p>")
    elif report.get("data_kind") == "mixed":
        parts.append("<p>此报告包含 Fixture。每次执行的数据标记见用例详情。</p>")
    def percent(value):
        return "未判定" if value is None else f"{value:.1%}"
    parts.append(f"<p>{summary['total_cases']} 道用例 · {summary['total_attempts']} 次执行 · "
                 f"执行失败 {summary['execution']['failed']} 次 · "
                 f"Case 通过率 {percent(summary['case_pass_rate'])} · "
                 f"检查项通过率 {percent(summary['check_pass_rate'])} · "
                 f"检查项可判定覆盖率 {percent(summary['decidable_coverage'])}</p>")
    if metrics := summary.get("task_metrics"):
        completion = metrics["task_completion"]
        parts.append(f"<h2>任务结果与重复成功率</h2><p>任务目标通过率 {percent(completion['pass_rate'])}"
                     f" · 可判定覆盖率 {percent(completion['decidable_coverage'])}"
                     f" · 纳入 {metrics['observed_attempts']} 次，排除 {metrics['excluded_attempts']} 次。</p>"
                     f"<p>{escape(metrics['note'])}</p>"
                     "<table><thead><tr><th>k</th><th>完整组/总组</th><th>Pass@k</th>"
                     "<th>Pass@k 覆盖率</th><th>Pass^k</th><th>Pass^k 覆盖率</th></tr></thead><tbody>")
        for row in metrics["repeated_success"]:
            any_result, all_result = row["pass_at_k"], row["pass_power_k"]
            parts.append(f"<tr><td>{row['k']}</td><td>{row['complete_groups']}/{row['cases']}</td>"
                         f"<td>{percent(any_result['pass_rate'])}</td><td>{percent(any_result['decidable_coverage'])}</td>"
                         f"<td>{percent(all_result['pass_rate'])}</td><td>{percent(all_result['decidable_coverage'])}</td></tr>")
        parts.append("</tbody></table>")
    parts.append("<h2>七维结果</h2><table><thead><tr><th>维度</th><th>失败</th><th>缺证据</th><th>通过</th>"
                 "<th>不适用</th></tr></thead><tbody>")
    for dimension, counts in summary["dimensions"].items():
        cells = "".join(f"<td>{counts[state]}</td>" for state in STATUSES)
        name, role, _ = DIMENSION_INFO.get(dimension, (dimension, "", ""))
        parts.append(f"<tr><th>{escape(name)}<br><small>{escape(role)}</small></th>{cells}</tr>")
    parts.append("</tbody></table>")
    for title, value in [
        ("运行及评分器快照", {key: value for key, value in report.items() if key not in {"summary", "cases", "case_contexts"}}),
        ("执行、检查和用例统计", {key: summary[key] for key in ("execution", "checks", "cases")}),
        ("耗时、Token 和成本", {key: summary[key] for key in ("agent", "judge")}),
        ("重复结果与不可观测项", {key: summary[key] for key in ("repeats", "unobservable_attempts")}),
        ("失败检查", summary["failed_checks"]),
    ]:
        parts.append(f"<details><summary>{title}</summary>{json_block(value)}</details>")
    parts.append("<h2>用例结果</h2>")
    for row in report["cases"]:
        title = escape(row.get("title", row["case_id"]))
        context = report.get("case_contexts", {}).get(row["case_id"]) or historical_context(row)
        execution = row["execution"]
        parts.append(f"<section><h3>{title} · 执行 {row['repeat_index'] + 1}</h3>"
                     f"<p>执行 {escape(execution['status'])} · 评测 {escape(row['case_status'])}</p>")
        if "http_elapsed_ms" in execution:
            external = escape(execution.get("external_status") or "—")
            parts.append(f"<p>HTTP {execution.get('http_status') or '—'} · {execution['http_elapsed_ms']} ms · 外部状态 {external}</p>")
        parts.append(f"<p><b>场景：</b>{escape(context.get('description') or '该 Case 未提供业务场景描述。')}</p>")
        if context.get("scenario_goal"):
            parts.append(f"<p><b>任务目标：</b>{escape(context['scenario_goal'])}</p>")
        parts.append("<details><summary>Case 输入与预期定义</summary>" + json_block({key: context[key]
                     for key in ("case_id", "case_version", "input", "turns", "expected") if key in context}) + "</details>")
        parts.append("<ul>")
        for check in project_attempt(row, context)["checks"]:
            refs = ", ".join(check["evidence_refs"])
            links = "".join(' <a href="/project-b/#trace?' + escape(urlencode(evidence["span_ref"])) + '">定位 Span</a>'
                            for evidence in check["evidence"] if evidence.get("span_ref"))
            score = f" · 评分 {check['score']:.3g}" if check.get("score") is not None else ""
            name = check.get("name") or "未命名检查 · " + check["check_id"]
            parts.append(f"<li><h4>{escape(name)} · {escape(STATUS_LABELS.get(check['status'], check['status']))}{score}</h4>"
                         f"<small>{escape(check['check_id'])} · {escape(DIMENSION_INFO.get(check['dimension'], ('',))[0])}</small>"
                         f"<p><b>评测目的：</b>{escape(check.get('purpose') or '未填写评测目的')}</p>"
                         f"<p><b>检查字段 / 方法：</b>{escape(check.get('source') or '内置规则，多证据')} · "
                         f"{escape(METHOD_LABELS.get(check['type'], check['type']))}</p>"
                         + (f"<p><b>评分标准：</b>{escape(check['criterion'])}</p>" if check.get("criterion") else "")
                         + f"<div><b>预期值：</b>{explanation_value(check['target'])}</div>"
                         f"<div><b>实际值：</b>{explanation_value(check['actual'], check['target'].get('kind'))}</div>"
                         f"<p><b>判定原因：</b>{escape(check.get('display_reason') or '')} {escape(check.get('reason') or '未记录')}</p>"
                         f"<p><b>证据引用：</b><code>{escape(refs or '无引用')}</code>{links}</p></li>")
        data = {key: value for key, value in row.items() if key != "checks"}
        parts.append("</ul><details><summary>用例输入、输出与执行证据</summary>"
                     + json_block(data) + "</details></section>")
    return "\n".join(parts) + "\n</html>\n"
