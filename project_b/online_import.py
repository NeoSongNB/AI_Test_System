"""Convert manually verified business execution records into Collector evidence."""

from .assertions import json_value
from .online_metrics import epoch, finite, timestamp
from .records import normalize_trace
from .service import fields
from .store import invalid
from .trace_api import EXPORT_FORMAT, accept_import
from .trace_protocol import validate_id


def import_execution(center, payload, *, preview=False):
    fields(payload, ("agent_id", "agent_version", "record_id", "record", "confirmed_real"),
           ("task_type", "outcome_verified", "reference", "business_context"))
    agent, version, identity = (payload[key] for key in ("agent_id", "agent_version", "record_id"))
    try:
        for identifier in (agent, version, identity):
            validate_id(identifier)
    except ValueError as exc:
        raise invalid("导入须提供有效的 Agent、版本及业务记录 ID。") from exc
    center.backend.agents.detail(agent)
    record = payload["record"]
    fields(record, ("execution",), ("source", "data_kind", "run_id", "trial_id", "record_version", "case_id",
           "case_version", "repeat_index", "source_task_id", "input_ref", "environment_id", "input", "output",
           "trace", "turns", "metrics", "observation", "artifacts", "business_state", "error"))
    if (payload["confirmed_real"] is not True or record.get("run_id") is not None or record.get("trial_id") is not None
            or record.get("data_kind") in ("fixture", "mock", "synthetic", "offline", "patrol", "ai_generated")
            or record.get("source") in ("fixture", "offline", "patrol", "rescore", "mock")):
        raise invalid("只接受经确认的真实业务运行记录。")
    execution = record["execution"]
    if not isinstance(execution, dict):
        raise invalid("execution 须为执行状态对象。")
    start = execution.get("started_at")
    finish = execution.get("finished_at")
    has_timing = start is not None and finish is not None
    # A reproducible placeholder only carries the wire envelope. The online projection keeps duration unknown.
    if has_timing:
        start, finish = epoch(start), epoch(finish)
        if finish < start:
            raise invalid("结束时间须晚于或等于开始时间。")
    else:
        explicit = finish if finish is not None else start
        start = finish = epoch(explicit) if explicit is not None else 946684800
    status = {"completed": "ok", "failed": "error", "cancelled": "cancelled"}.get(execution.get("status"))
    observed = record.get("observation") or {}
    metrics = record.get("metrics") or {}
    if not isinstance(observed, dict) or not isinstance(metrics, dict):
        raise invalid("observation 和 metrics 须为 JSON 对象。")
    elapsed = metrics.get("agent_elapsed_ms")
    timing_unknown = not has_timing and not finite(elapsed)
    root = {"span_id": "import-root", "parent_span_id": None, "name": "导入业务执行记录", "type": "agent",
            "start_time": timestamp(start), "end_time": timestamp(finish), "status": status or "ok",
            "duration_ms": elapsed if finite(elapsed) else (finish - start) * 1000}
    if observed.get("input_output") is not False:
        for key in ("input", "output"):
            if key in record:
                root[key] = json_value(record[key], 12 * 1024, key)
    if isinstance(execution.get("error"), dict):
        root["error"] = execution["error"]
    usage = {"total_tokens": metrics.get("agent_tokens") if observed.get("token_usage") is not False else None,
             "cost": metrics.get("agent_cost") if observed.get("cost") is not False else None,
             "currency": metrics.get("currency")}
    trusted = payload.get("outcome_verified") is True
    metadata = {"traffic_source": "online", "operator_import": True, "task_type": payload.get("task_type"),
                "environment_id": record.get("environment_id"), "task_id": record.get("source_task_id"),
                "execution_unknown": status is None, "timing_unknown": timing_unknown,
                "reported_duration_ms": root["duration_ms"] if not timing_unknown else None, "usage": usage,
                "outcome_verified": trusted}
    if trusted:
        metadata.update(outcome=record.get("business_state") if observed.get("business_state") is not False else None,
                        reference=payload.get("reference"), business_context=payload.get("business_context"),
                        artifacts=record.get("artifacts") if observed.get("artifacts") is not False else None)
    envelope = {"schema_version": "1", "agent_id": agent, "agent_version": version, "trace_id": identity,
                "metadata": json_value(metadata, 12 * 1024, "metadata"), "spans": [root],
                "end": {"status": status or "ok", "end_time": timestamp(finish), "expected_span_count": 1}}
    evidence = [{"content": envelope}]
    if observed.get("trace") is not False and record.get("trace") is not None:
        evidence.append({"content": {"events": normalize_trace(record["trace"])}})
    code, response = accept_import(center.backend, {"agent_id": agent, "document": {
        "format": EXPORT_FORMAT, "evidence": evidence}}, preview)
    return code, response
