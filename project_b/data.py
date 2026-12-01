
"""Versioned suites and validation for imported execution records."""

import math
import re

from .checks import CHECKS
from .store import invalid


TRACE_FIELDS = {
    "retrieval": ("documents",),
    "node": ("name", "status"),
    "retry": ("artifact_ids",),
    "permission": ("authorized", "returned_ids"),
    "rule_applied": ("version_id", "rule_count"),
    "artifact": ("artifact_id", "readable"),
}
RECORD_FIELDS = ("case_id", "workflow", "source_task_id", "applied_rule_version_id", "environment_id", "input_ref")
EVIDENCE_FIELDS = ("output", "trace", "metrics", "artifacts", "error")


def text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 512


def number(value):
    if type(value) is int:
        return abs(value) <= 2**53
    return type(value) is float and math.isfinite(value)


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value) is not None


def trace_data(event_type, data):
    if not isinstance(data, dict):
        raise invalid("事件 data 必须是对象。")
    result = {key: data[key] for key in TRACE_FIELDS[event_type] if key in data}
    if event_type == "retrieval" and "documents" in result:
        documents = result["documents"]
        if not isinstance(documents, list) or any(not isinstance(item, dict) for item in documents):
            raise invalid("召回事件 documents 必须是对象列表。")
        result["documents"] = [
            {key: value for key, value in item.items()
             if key in ("id", "version", "excerpt") and isinstance(value, str)}
            for item in documents
        ]
    elif event_type in {"retry", "permission"}:
        for key in ("artifact_ids", "returned_ids"):
            if key in result and (not isinstance(result[key], list) or not all(text(x) for x in result[key])):
                raise invalid(f"事件 {key} 必须是字符串列表。")
        if "authorized" in result and type(result["authorized"]) is not bool:
            raise invalid("授权结果必须是布尔值。")
    else:
        for key, value in result.items():
            if key in {"name", "status", "version_id", "artifact_id"} and not text(value):
                raise invalid(f"事件 {key} 必须是字符串。")
            if key == "rule_count" and (type(value) is not int or value < 0):
                raise invalid("rule_count 必须是非负整数。")
            if key == "readable" and type(value) is not bool:
                raise invalid("readable 必须是布尔值。")
    return result


def normalize_record(record):
    if not isinstance(record, dict) or not all(text(record.get(field)) for field in RECORD_FIELDS):
        raise invalid("执行记录缺少 case、工作流、来源任务、版本、环境或输入引用。")
    if not all(field in record for field in EVIDENCE_FIELDS):
        raise invalid("执行记录缺少 output、trace、metrics、artifacts 或 error。")
    output, trace, metrics, artifacts, error = (record[field] for field in EVIDENCE_FIELDS)
    if output is not None and not isinstance(output, dict):
        raise invalid("output 必须是对象或 null。")
    if not isinstance(trace, list) or not isinstance(metrics, dict) or not isinstance(artifacts, list):
        raise invalid("trace 和 artifacts 必须是列表，metrics 必须是对象。")
    if error is not None:
        if not isinstance(error, dict) or not all(text(error.get(key)) for key in ("code", "message")):
            raise invalid("error 必须是含 code、message 的对象或 null。")
        error = {key: error[key] for key in ("code", "message")}

    cleaned_events = []
    seen = set()
    previous = -1
    for event in trace:
        if not isinstance(event, dict) or not text(event.get("id")) or type(event.get("seq")) is not int:
            raise invalid("每个事件必须包含有效的 id 和整数 seq。")
        event_id, sequence, event_type = event["id"], event["seq"], event.get("type")
        if event_id in seen or sequence <= previous:
            raise invalid("事件 ID 不得重复，seq 必须严格递增。")
        if not isinstance(event_type, str) or event_type not in TRACE_FIELDS:
            raise invalid("未知的执行事件类型。")
        cleaned_events.append({"id": event_id, "seq": sequence, "type": event_type,
                               "data": trace_data(event_type, event.get("data"))})
        seen.add(event_id)
        previous = sequence

    cleaned_metrics = {}
    for field in ("agent_elapsed_ms", "agent_tokens"):
        value = metrics.get(field)
        if value is not None and (type(value) is not int or value < 0 or not number(value)):
            raise invalid(f"{field} 必须是非负整数或 null。")
        cleaned_metrics[field] = value

    cleaned_artifacts = []
    for item in artifacts:
        if not isinstance(item, dict) or not all(text(item.get(key)) for key in ("id", "kind", "ref", "version")):
            raise invalid("产物必须包含 id、kind、ref 和 version。")
        if "readable" in item and type(item["readable"]) is not bool:
            raise invalid("产物 readable 必须是布尔值。")
        cleaned_artifacts.append({key: item[key] for key in ("id", "kind", "ref", "version", "readable") if key in item})

    if output is not None:
        if "text" in output and (not isinstance(output["text"], str) or len(output["text"]) > 16_000):
            raise invalid("output.text 须为不超过 16000 字符的文本。")
        output = {key: output[key] for key in ("text", "status") if isinstance(output.get(key), str)}
    return {**{key: record[key] for key in RECORD_FIELDS}, "output": output,
            "trace": cleaned_events, "metrics": cleaned_metrics, "artifacts": cleaned_artifacts, "error": error}


def validate_records(suite, rule_version, records):
    if not isinstance(records, list) or len(records) != len(suite["cases"]):
        raise invalid("每道题必须恰有一条执行记录。")
    expected = {case["case_id"]: case["input_ref"] for case in suite["cases"]}
    normalized = {}
    for record in records:
        row = normalize_record(record)
        case_id = row["case_id"]
        if case_id in normalized or case_id not in expected:
            raise invalid("记录包含重复或未知的用例。")
        if (row["workflow"], row["applied_rule_version_id"], row["input_ref"]) != (
            suite["workflow"], rule_version["id"], expected[case_id]
        ):
            raise invalid("记录的工作流、规则版本或输入引用与本次套题不一致。")
        rule_events = [event["data"] for event in row["trace"] if event["type"] == "rule_applied"]
        if rule_version["rules"] and (
            len(rule_events) != 1 or rule_events[0].get("version_id") != rule_version["id"]
            or rule_events[0].get("rule_count") != len(rule_version["rules"])
        ):
            raise invalid("含修正规则的版本须包含与实际规则版本相符的 rule_applied 事件。")
        normalized[case_id] = row
    if len({row["environment_id"] for row in normalized.values()}) != 1:
        raise invalid("同一运行只能包含一个环境快照。")
    if len({row["source_task_id"] for row in normalized.values()}) != len(normalized):
        raise invalid("每道题必须有独立的来源任务 ID。")
    return [normalized[case["case_id"]] for case in suite["cases"]]


def normalize_suite(payload):
    if not isinstance(payload, dict) or set(payload) != {"suite_id", "suite_version", "title", "cases"}:
        raise invalid("套题 JSON 需要 suite_id、suite_version、title 和 cases。")
    suite_id, version, title, cases = (payload[key] for key in ("suite_id", "suite_version", "title", "cases"))
    if not identifier(suite_id) or len(suite_id) > 48:
        raise invalid("套题 ID 须为 1–48 个小写字母、数字、短横线或下划线。")
    if not isinstance(version, str) or re.fullmatch(r"[1-9][0-9]{0,8}", version) is None:
        raise invalid("套题版本须为正整数字符串。")
    if not text(title) or not isinstance(cases, list) or not 1 <= len(cases) <= 25:
        raise invalid("套题需要有效标题和 1–25 道用例。")

    normalized = []
    seen = set()
    for case in cases:
        row = normalize_case(case, suite_id, version)
        if row["case_id"] in seen:
            raise invalid("用例 ID 须唯一。")
        seen.add(row["case_id"])
        normalized.append(row)
    return {"suite_id": suite_id, "suite_version": version, "title": title.strip(),
            "workflow": "agent-" + suite_id, "cases": normalized}


def normalize_case(case, suite_id, version):
    required = {"case_id", "title", "input"}
    optional = {"rubric", "checks", "expected", "guard_for"}
    if not isinstance(case, dict) or required - case.keys() or case.keys() - required - optional:
        raise invalid("每道用例需要 case_id、title、input。")
    case_id, title, question = (case[key] for key in ("case_id", "title", "input"))
    if not identifier(case_id) or not text(title):
        raise invalid("须提供有效的用例 ID 和标题。")
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 12000:
        raise invalid("用例 input 须为 1–12000 字符的文本。")

    expected = case.get("expected", {})
    if not isinstance(expected, dict) or expected.keys() - {"status", "document_id", "document_version"}:
        raise invalid("expected 只接受 status、document_id、document_version。")
    if not all(text(value) for value in expected.values()):
        raise invalid("expected 字段须为有效文本。")
    expected = dict(expected)
    if "rubric" in case:
        rubric = case["rubric"]
        if not isinstance(rubric, str) or not 1 <= len(rubric.strip()) <= 4000:
            raise invalid("用例 rubric 须为 1–4000 字符的文本。")
        expected["rubric"] = rubric.strip()

    checks = case.get("checks", ["online_judgment", "elapsed_recorded"])
    if (not isinstance(checks, list) or not checks
            or not all(isinstance(key, str) and key in CHECKS for key in checks)
            or len(checks) != len(set(checks))):
        raise invalid("checks 须为非空且不重复的受支持检查项列表。")
    required_values = {
        "online_judgment": {"rubric"}, "output_status": {"status"},
        "reference_retrieved": {"document_id", "document_version"},
    }
    if any(required_values.get(key, set()) - expected.keys() for key in checks):
        raise invalid("检查项缺少对应的预期值或评分标准。")
    guards = case.get("guard_for", ["online_judgment"] if "online_judgment" in checks else [])
    if not isinstance(guards, list) or not all(isinstance(key, str) and key in checks for key in guards):
        raise invalid("guard_for 只能引用用例自己的检查项。")
    return {"case_id": case_id, "title": title.strip(), "input": question.strip(),
            "input_ref": f"{suite_id}@{version}/{case_id}", "expected": expected,
            "checks": checks, "guard_for": guards}
