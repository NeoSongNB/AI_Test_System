"""Validate fixture and imported records without altering their original JSON."""

from collections import Counter
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json

from .assertions import json_equal, json_value, numeric
from .data import identifier, text
from .store import invalid


TRACE_FIELDS = {
    "retrieval": ("documents",),
    "node": ("name", "status"),
    "retry": ("artifact_ids",),
    "permission": ("authorized", "returned_ids"),
    "rule_applied": ("version_id", "rule_count"),
    "artifact": ("artifact_id", "readable"),
}


def trace_data(event_type, data):
    if not isinstance(data, dict):
        raise invalid("事件 data 必须是对象。")
    result = {key: data[key] for key in TRACE_FIELDS.get(event_type, ()) if key in data}
    if event_type == "retrieval" and "documents" in result:
        documents = result["documents"]
        if not isinstance(documents, list) or any(not isinstance(item, dict) for item in documents):
            raise invalid("召回事件 documents 必须是对象列表。")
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
    return data



RECORD_VERSION = "1"
MAX_REPEATS = 10
MAX_ATTEMPTS = 200
OBSERVATION_KEYS = {"input_output", "trace", "token_usage", "business_state", "cost", "artifacts"}
EXECUTION_STATES = {"completed", "failed"}


def quantity(value, field, integer=True):
    if value is not None and (not numeric(value) or value < 0
                              or (integer and (type(value) is not int or value > 2**53))):
        raise invalid(f"{field} 须为非负{'整数' if integer else '数字'}或 null。")
    return value


def normalize_trace(trace):
    if not isinstance(trace, list) or len(trace) > 500:
        raise invalid("trace 须为最多 500 个事件的数组。")
    json_value(trace, 256 * 1024, "trace")
    result, seen = [], set()
    previous = -1
    for event in trace:
        if not isinstance(event, dict) or not text(event.get("id")) or type(event.get("seq")) is not int:
            raise invalid("每个事件须包含有效的 id 和整数 seq。")
        event_id, sequence, kind = event["id"], event["seq"], event.get("type")
        if event_id in seen or sequence <= previous or not text(kind):
            raise invalid("事件类型无效、ID 重复或 seq 未严格递增。")
        result.append({**event, "data": trace_data(kind, event.get("data"))})
        seen.add(event_id)
        previous = sequence
    return result


def normalize_artifacts(artifacts):
    if not isinstance(artifacts, list) or len(artifacts) > 100:
        raise invalid("artifacts 须为最多 100 个产物的数组。")
    for item in artifacts:
        if not isinstance(item, dict) or not all(text(item.get(key)) for key in ("id", "kind", "version")):
            raise invalid("产物须包含 id、kind、ref 和 version。")
        ref = item.get("ref")
        if not isinstance(ref, str) or not ref.strip() or len(ref) > 4096:
            raise invalid("产物 ref 须为不超过 4096 字符的非空文本。")
        if "readable" in item and type(item["readable"]) is not bool:
            raise invalid("产物 readable 须为布尔值。")
    return json_value(artifacts, 128 * 1024, "artifacts")


def time_value(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 64:
        raise invalid("执行时间须为含时区的 ISO 8601 日期时间。")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise invalid("执行时间须为含时区的 ISO 8601 日期时间。") from exc
    if parsed.utcoffset() is None:
        raise invalid("执行时间须包含时区。")
    return parsed


def normalize_execution(record):
    execution = record.get("execution", {})
    if not isinstance(execution, dict):
        raise invalid("execution 须为对象。")
    error = execution.get("error", record.get("error"))
    if "error" in record and "error" in execution and not json_equal(record["error"], error):
        raise invalid("顶层 error 与 execution.error 不一致。")
    if error is not None and (not isinstance(error, dict) or not all(text(error.get(key)) for key in ("code", "message"))):
        raise invalid("error 须为包含 code、message 的对象或 null。")
    status = execution.get("status", "failed" if error else "completed")
    if not isinstance(status, str) or status not in EXECUTION_STATES:
        raise invalid("execution.status 须为 completed 或 failed。")
    if (status == "failed") != (error is not None):
        raise invalid("执行失败须记录原因，completed 须使用 null error。")
    start = time_value(execution.get("started_at"))
    end = time_value(execution.get("finished_at"))
    if start is not None and end is not None and end < start:
        raise invalid("执行结束时间早于开始时间。")
    elapsed = quantity(execution.get("elapsed_ms"), "execution.elapsed_ms")
    return {"status": status, "started_at": execution.get("started_at"), "finished_at": execution.get("finished_at"),
            "elapsed_ms": elapsed, "error": error}


def normalize_turns(turns, case, completed, observed):
    if not isinstance(turns, list) or len(turns) > 20:
        raise invalid("记录 turns 须为最多 20 轮的数组。")
    questions = case["turns"]
    allowed_length = len(questions) if questions else 1
    if len(turns) > allowed_length or (questions and completed and observed and len(turns) != len(questions)):
        raise invalid("记录轮次数量与用例定义不符。")
    for index, turn in enumerate(turns):
        if (not isinstance(turn, dict) or type(turn.get("turn_index")) is not int
                or turn["turn_index"] != index or not {"input", "output"} <= turn.keys()):
            raise invalid("每轮须按顺序提供 turn_index、input 和 output。")
        expected_input = questions[index] if questions else case["input"]
        if not json_equal(turn["input"], expected_input):
            raise invalid("记录的轮次输入与固定用例不一致。")
        json_value(turn["input"], 64 * 1024, "turn.input")
        json_value(turn["output"], 128 * 1024, "turn.output")
        quantity(turn.get("elapsed_ms"), "turn.elapsed_ms")
    return json_value(turns, 384 * 1024, "turns")


def normalize_record(record, case, suite, rule_version, mode, index):
    if record.get("record_version", RECORD_VERSION) != RECORD_VERSION:
        raise invalid("当前支持的 record_version 为 1。")
    for key, value in (("workflow", suite["workflow"]), ("input_ref", case["input_ref"]),
                       ("case_version", case["case_version"]),
                       ("applied_rule_version_id", rule_version["id"] if rule_version else None)):
        if key in record and record[key] != value:
            raise invalid("记录的作用域、规则版本或输入引用与本次测试集不一致。")
    execution = normalize_execution(record)
    external = mode == "external_http"
    if external:
        execution.update({key: record['execution'].get(key) for key in ('http_status', 'http_elapsed_ms', 'external_status')})
    json_value(record.get("output"), 128 * 1024, "output")
    trace = normalize_trace(record.get("trace", []))
    artifacts = normalize_artifacts(record.get("artifacts", []))
    metrics = record.get("metrics", {})
    if not isinstance(metrics, dict):
        raise invalid("metrics 须为对象。")
    metrics = {**metrics, "agent_elapsed_ms": quantity(metrics.get("agent_elapsed_ms", None if external else execution["elapsed_ms"]), "agent_elapsed_ms"),
               "agent_tokens": quantity(metrics.get("agent_tokens"), "agent_tokens"),
               "agent_cost": quantity(metrics.get("agent_cost"), "agent_cost", integer=False)}
    json_value(metrics, 16 * 1024, "metrics")
    if not external:
        if execution["elapsed_ms"] is None:
            execution["elapsed_ms"] = metrics["agent_elapsed_ms"]
        elif metrics["agent_elapsed_ms"] is not None and execution["elapsed_ms"] != metrics["agent_elapsed_ms"]:
            raise invalid("execution.elapsed_ms 与 metrics.agent_elapsed_ms 不一致。")
    observed = record.get("observation", {})
    if not isinstance(observed, dict) or observed.keys() - OBSERVATION_KEYS or any(type(value) is not bool for value in observed.values()):
        raise invalid("observation 须提供受支持的布尔标记。")
    observation = {"input_output": "output" in record or bool(record.get("turns")), "trace": "trace" in record,
                   "token_usage": metrics["agent_tokens"] is not None, "cost": metrics["agent_cost"] is not None,
                   "business_state": False, **observed}
    if trace and not observation["trace"] or (
        metrics["agent_tokens"] is not None and not observation["token_usage"]
        or metrics["agent_cost"] is not None and not observation["cost"]
    ):
        raise invalid("观测标记与已提供的证据冲突。")
    business = {}
    if external or "business_state" in record:
        business["business_state"] = json_value(record.get("business_state"), 128 * 1024, "business_state")
        if "business_state" not in observed:
            observation["business_state"] = "business_state" in record
    if external:
        business["input"] = case["input"]
    turns = normalize_turns(record.get("turns", []), case, execution["status"] == "completed", observation["input_output"])
    task_id = record.get("source_task_id")
    if task_id is not None and not text(task_id):
        raise invalid("source_task_id 须为有效文本。")
    if task_id is None:
        material = json.dumps([mode, suite["suite_id"], case["case_id"], index, record], sort_keys=True, ensure_ascii=False)
        task_id = mode + "-" + sha256(material.encode("utf-8")).hexdigest()[:24]
    environment = record.get("environment_id", "fixture" if mode == "fixture" else "imported")
    if not text(environment):
        raise invalid("environment_id 须为有效文本。")
    kind = record.get("data_kind", "fixture" if mode == "fixture" else "submitted")
    allowed_kinds = (mode,) if mode in ("fixture", "external_http") else ("fixture", "submitted")
    if kind not in allowed_kinds:
        raise invalid("data_kind 与运行模式不兼容。")
    rule_events = [event["data"] for event in trace if event["type"] == "rule_applied"]
    if rule_version and rule_version["rules"] and (
        len(rule_events) != 1 or rule_events[0].get("version_id") != rule_version["id"]
        or rule_events[0].get("rule_count") != len(rule_version["rules"])
    ):
        raise invalid("含修正规则的版本须包含匹配的 rule_applied 事件。")
    return {"record_version": RECORD_VERSION, "case_id": case["case_id"], "case_version": case["case_version"],
            "workflow": suite["workflow"], "input_ref": case["input_ref"], "repeat_index": index,
            "applied_rule_version_id": rule_version["id"] if rule_version else None,
            "source_task_id": task_id, "environment_id": environment, "source": mode, "data_kind": kind,
            "output": record.get("output"), "turns": turns, "trace": trace,
            "metrics": metrics, "artifacts": artifacts, "error": execution["error"],
            "execution": execution, "observation": observation, **business}


def prepare_records(suite, rule_version, inputs, mode, repeat_count):
    if type(repeat_count) is not int or not 1 <= repeat_count <= MAX_REPEATS:
        raise invalid(f"repeat_count 须在 1 到 {MAX_REPEATS} 之间。")
    cases = {case["case_id"]: case for case in suite["cases"] if case["enabled"]}
    if not cases or len(cases) * repeat_count > MAX_ATTEMPTS:
        raise invalid(f"运行须包含启用用例且执行次数不得超过 {MAX_ATTEMPTS}。")
    if not isinstance(inputs, list) or len(inputs) > MAX_ATTEMPTS:
        raise invalid("执行数据须为符合执行次数限制的数组。")
    json_value(inputs, 768 * 1024, "执行数据")
    by_case = {}
    for record in inputs:
        if not isinstance(record, dict) or not identifier(record.get("case_id")) or record["case_id"] not in cases:
            raise invalid("记录包含未知或禁用的用例。")
        by_case.setdefault(record["case_id"], []).append(record)
    rows = []
    for case_id, case in cases.items():
        submitted = by_case.get(case_id, [])
        template = mode == "fixture" and len(submitted) == 1 and "repeat_index" not in submitted[0]
        if not template and len(submitted) != repeat_count:
            raise invalid("每个启用用例须为每次重复提供一条执行记录。")
        if template:
            entries = {index: deepcopy(submitted[0]) for index in range(repeat_count)}
            if repeat_count > 1:
                for record in entries.values():
                    record.pop("source_task_id", None)
        else:
            entries = {}
            for record in submitted:
                index = record.get("repeat_index", 0)
                if type(index) is not int or not 0 <= index < repeat_count or index in entries:
                    raise invalid("repeat_index 须唯一且在 0 到 repeat_count-1 之间。")
                entries[index] = record
        for index, record in sorted(entries.items()):
            row = normalize_record(record, case, suite, rule_version, mode, index)
            rows.append(row)
    if any(count > 1 for count in Counter(row["source_task_id"] for row in rows).values()):
        raise invalid("每次执行须有独立的来源任务 ID。")
    if len({row["environment_id"] for row in rows}) != 1:
        raise invalid("同一运行只能包含一个环境标识。")
    return rows
