"""JSON summaries and self-contained HTML reports."""

import json
import math
from collections import Counter, defaultdict
from html import escape

from .checks import DIMENSIONS, STATUSES, combine


def rates(counts):
    decided = counts["pass"] + counts["fail"]
    relevant = decided + counts["unknown"]
    return {"pass_rate": counts["pass"] / decided if decided else None,
            "decidable_coverage": decided / relevant if relevant else None}


def distribution(values):
    counts = Counter(values)
    return {status: counts[status] for status in STATUSES}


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


def build_report(status, rows):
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
        "failed_checks": [{"case_id": row["case_id"], "repeat_index": row["repeat_index"], "check_id": check["check_id"],
                           "reason": check["reason"]} for row in rows for check in row["checks"] if check["status"] == "fail"],
    }
    if status.get("agent"):
        summary["unobservable_attempts"]["artifacts"] = sum(not row["observation"].get("artifacts") for row in rows)
        summary["http_elapsed_ms"] = metric_summary([row["execution"].get("http_elapsed_ms") for row in rows])
    return {**status, "summary": summary, "cases": rows}


def json_block(value):
    return "<pre>" + escape(json.dumps(value, ensure_ascii=False, indent=2)) + "</pre>"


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
    parts.append("<h2>七维结果</h2><table><thead><tr><th>维度</th><th>失败</th><th>缺证据</th><th>通过</th>"
                 "<th>不适用</th></tr></thead><tbody>")
    for dimension, counts in summary["dimensions"].items():
        cells = "".join(f"<td>{counts[state]}</td>" for state in STATUSES)
        parts.append(f"<tr><th>{escape(dimension)}</th>{cells}</tr>")
    parts.append("</tbody></table>")
    for title, value in [
        ("运行及评分器快照", {key: value for key, value in report.items() if key not in {"summary", "cases"}}),
        ("执行、检查和用例统计", {key: summary[key] for key in ("execution", "checks", "cases")}),
        ("耗时、Token 和成本", {key: summary[key] for key in ("agent", "judge")}),
        ("重复结果与不可观测项", {key: summary[key] for key in ("repeats", "unobservable_attempts")}),
        ("失败检查", summary["failed_checks"]),
    ]:
        parts.append(f"<details><summary>{title}</summary>{json_block(value)}</details>")
    parts.append("<h2>用例结果</h2>")
    for row in report["cases"]:
        title = escape(row.get("title", row["case_id"]))
        execution = row["execution"]
        parts.append(f"<section><h3>{title} · 执行 {row['repeat_index'] + 1}</h3>"
                     f"<p>执行 {escape(execution['status'])} · 评测 {escape(row['case_status'])}</p>")
        if "http_elapsed_ms" in execution:
            external = escape(execution.get("external_status") or "—")
            parts.append(f"<p>HTTP {execution.get('http_status') or '—'} · {execution['http_elapsed_ms']} ms · 外部状态 {external}</p>")
        parts.append("<ul>")
        for check in row["checks"]:
            refs = ", ".join(check["evidence_refs"])
            score = f" · 评分 {check['score']:.3g}" if check.get("score") is not None else ""
            parts.append(f"<li><b>{escape(check['check_id'])} · {escape(check['status'])}{score}</b>"
                         f" {escape(check['reason'])} <small>{escape(refs)}</small></li>")
        data = {key: value for key, value in row.items() if key != "checks"}
        parts.append("</ul><details><summary>用例输入、输出与执行证据</summary>"
                     + json_block(data) + "</details></section>")
    return "\n".join(parts) + "\n</html>\n"
