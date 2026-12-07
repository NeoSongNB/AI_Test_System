"""Read the Collector's normalized evidence and compute online-only metrics."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
from itertools import groupby
import json
import math
from statistics import mean

from .store import ApiError, invalid

DIMENSIONS = ("agent_id", "agent_version", "environment_id", "task_type", "model", "skill", "tool")
OBSERVED = {"complete", "empty"}
LABELS = {"llm": "model", "model": "model", "llm_call": "model", "skill": "skill", "tool": "tool", "tool_call": "tool"}
GRAINS = {"minute": 60, "hour": 3600, "day": 86400}
MAX_TRACES = 20000
MAX_PROJECTED_BYTES = 48 * 1024 * 1024


def now_seconds():
    return datetime.now(timezone.utc).timestamp()


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def epoch(value):
    try:
        time = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if time.tzinfo is None or not 2000 <= time.year <= 2100:
            raise ValueError
        return time.timestamp()
    except (AttributeError, ValueError, TypeError) as exc:
        raise invalid("时间须为带时区的 ISO 8601 时间。") from exc


def finite(value):
    return type(value) in (int, float) and 0 <= value <= 1e15 and math.isfinite(value)


def quantity(value):
    return value if finite(value) else None


def rate(count, valid):
    return count / valid if valid else None


def measure(values, total, reducer=mean):
    values = [value for value in values if value is not None]
    return {"value": reducer(values) if values else None, "valid": len(values),
            "population": total, "coverage": rate(len(values), total)}


def percentile(values, fraction):
    values = sorted(values)
    index = fraction * (len(values) - 1)
    lower = math.floor(index)
    return values[lower] + (index - lower) * (values[math.ceil(index)] - values[lower])


def label(value):
    return value if isinstance(value, str) and 0 < len(value) <= 128 and value != "[REDACTED]" else None


def error_type(span):
    span = span or {}
    error = span.get("error") or {}
    return label(error.get("type")) or label(span.get("metadata", {}).get("error_type"))


def execution_status(value, issue=None):
    if issue and issue.lower() in {"timeout", "timeouterror", "deadlineexceeded", "deadline_exceeded"}:
        return "timeout"
    return {"ok": "ok", "completed": "ok", "success": "ok", "error": "error", "failed": "error",
            "cancelled": "cancelled", "timeout": "timeout"}.get(value)


def root_agent(spans):
    roots = [span for span in spans if span.get("parent_span_id") is None and span["type"] in {"agent", "agent_call"}]
    return roots[0] if len(roots) == 1 else None


def usage(metadata):
    fields = metadata.get("usage", metadata.get("token_usage", metadata))
    fields = fields if isinstance(fields, dict) else {}
    inputs = quantity(fields.get("input_tokens"))
    outputs = quantity(fields.get("output_tokens"))
    tokens = quantity(fields.get("total_tokens"))
    if tokens is None and inputs is not None and outputs is not None:
        tokens = inputs + outputs
    currency = label(fields.get("currency"))
    return {"tokens": tokens, "input_tokens": inputs, "output_tokens": outputs,
            "cost": quantity(fields.get("cost")) if currency else None, "currency": currency}


def outer_models(models, spans):
    ids = {span["span_id"] for span in models}
    parents = {span["span_id"]: span.get("parent_span_id") for span in spans}
    for span in models:
        parent = span.get("parent_span_id")
        visited = set()
        while parent in parents and parent not in ids and parent not in visited:
            visited.add(parent)
            parent = parents[parent]
        if parent not in ids:
            yield span


def span_stats(spans):
    for span in spans:
        kind = LABELS.get(span["type"].lower())
        if kind:
            meta = span.get("metadata", {})
            issue = error_type(span)
            yield {**usage(meta), "span_id": span["span_id"], "kind": kind,
                   "name": label(meta.get(kind)) or label(meta.get(kind + "_name")) or span["name"], "duration": quantity(span["duration_ms"]),
                   "source": span.get("source"),
                   "status": execution_status(span["status"], issue), "exception": issue}


def sum_known(values):
    return sum(values) if values and None not in values else None


def trace_stats(trace):
    spans = trace["spans"]
    metadata = trace.get("metadata") or {}
    root = root_agent(spans)
    usage_total = usage(metadata if "usage" in metadata else (root or {}).get("metadata", {}))
    observed = trace["collection_status"] in OBSERVED
    parts = list(span_stats(spans))
    all_models = {part["span_id"]: part for part in parts if part["kind"] == "model"}
    model_rows = [all_models[span["span_id"]] for span in outer_models(
        [span for span in spans if span["span_id"] in all_models], spans)]
    currencies = {part["currency"] for part in model_rows}
    if observed and usage_total["tokens"] is None:
        usage_total["tokens"] = sum_known([part["tokens"] for part in model_rows])
    if observed and usage_total["cost"] is None and len(currencies) == 1 and None not in currencies:
        usage_total.update(cost=sum_known([part["cost"] for part in model_rows]), currency=next(iter(currencies)))
    task_key = [trace["agent_id"], trace["agent_version"], label(metadata.get("environment_id"))]
    task_id = label(metadata.get("task_id"))
    task_key.extend(["task", task_id] if task_id else ["trace", trace["trace_id"]])
    online_id = sha256(json.dumps(task_key, ensure_ascii=False).encode()).hexdigest()
    issue = error_type(root)
    outcome = metadata.get("outcome")
    task_status = outcome.get("task_status") if isinstance(outcome, dict) else None
    verified_task = ("import" in trace.get("sources", []) and metadata.get("outcome_verified") is True
                     and task_status in ("completed", "failed"))
    ended = trace.get("end_time")
    received = trace.get("received_end_at")
    duration = trace["duration_ms"]
    if metadata.get("operator_import") is True and "import" in trace.get("sources", []):
        duration = metadata.get("reported_duration_ms")
    return {**usage_total, "online_execution_id": online_id, "task_id": task_id, "agent_id": trace["agent_id"],
            "agent_version": trace["agent_version"], "environment_id": task_key[2],
            "task_type": label(metadata.get("task_type")), "trace_id": trace["trace_id"],
            "task_outcome": task_status if verified_task else None,
            "duplicates": trace.get("duplicate_count") or 0, "conflicts": trace.get("conflict_count") or 0,
            "time": epoch(trace.get("start_time") or trace["created_at"]),
            "duration": None if metadata.get("timing_unknown") is True else quantity(duration),
            "status": None if metadata.get("execution_unknown") is True else execution_status(trace["execution_status"], issue), "exception": issue,
            "collection_status": trace["collection_status"], "span_count": len(spans), "parts": parts,
            "missing": [name for name in ("input", "output") if root is None or name not in root],
            "delay_ms": max(0, (epoch(received) - epoch(ended)) * 1000) if received and ended else None}


def read_traces(store, start, end, filters):
    """Read one consistent SQLite view of authorized and already scrubbed Collector records."""
    if store is None:
        return []
    # Trust an authenticated SDK publisher or a Collector operator import. Run-linked evidence is always excluded.
    conditions = ["(t.sdk=1 OR t.imported=1)", "t.run_id IS NULL", "t.trial_id IS NULL",
                  "json_extract(t.envelope,'$.metadata.traffic_source')='online'",
                  """NOT EXISTS(SELECT 1 FROM evidence original WHERE original.agent_id=t.agent_id
                     AND original.trace_id=t.trace_id AND original.source='import-original' AND
                     (json_extract(original.content,'$.declared.run_id') IS NOT NULL OR
                      json_extract(original.content,'$.declared.trial_id') IS NOT NULL))""",
                  "CASE WHEN json_extract(t.envelope,'$.metadata.operator_import')=1 AND t.start_time LIKE '2000-01-01%' "
                  "THEN t.created_at ELSE coalesce(t.start_time,t.created_at) END>=?",
                  "CASE WHEN json_extract(t.envelope,'$.metadata.operator_import')=1 AND t.start_time LIKE '2000-01-01%' "
                  "THEN t.created_at ELSE coalesce(t.start_time,t.created_at) END<?"]
    args = [timestamp(start), timestamp(end)]
    for key in ("agent_id", "agent_version"):
        if key in filters:
            conditions.append(f"t.{key}=?")
            args.append(filters[key])
    for key in ("environment_id", "task_type"):
        if key in filters:
            conditions.append(f"json_extract(t.envelope,'$.metadata.{key}')=?")
            args.append(filters[key])
    for key in ("model", "skill", "tool"):
        if key in filters:
            aliases = [name for name, kind in LABELS.items() if kind == key]
            conditions.append(f"""EXISTS (SELECT 1 FROM spans s WHERE s.agent_id=t.agent_id AND s.trace_id=t.trace_id
                AND s.source IN ('sdk','import') AND lower(s.type) IN ({','.join('?' for _ in aliases)})
                AND coalesce(json_extract(s.payload,'$.metadata.{key}'),json_extract(s.payload,'$.metadata.{key}_name'),s.name)=?)""")
            args.extend([*aliases, filters[key]])
    where = " AND ".join(conditions)
    with store.connect(snapshot=True) as db:
        rows = db.execute(f"""SELECT t.agent_id,t.trace_id,coalesce(d.duplicates,0) AS duplicate_count,
                      coalesce(d.conflicts,0) AS conflict_count,(SELECT min(received_at) FROM evidence e
                      WHERE e.agent_id=t.agent_id AND e.trace_id=t.trace_id AND e.source IN ('sdk','import')
                      AND json_type(e.content,'$.end')='object') AS received_end_at
                      FROM traces t LEFT JOIN (SELECT agent_id,trace_id,sum(duplicate_count) AS duplicates,
                       sum(conflict_count) AS conflicts FROM trace_delivery WHERE minute>=? AND minute<=?
                       GROUP BY agent_id,trace_id) d USING(agent_id,trace_id) WHERE {where}
                      ORDER BY coalesce(t.start_time,t.created_at),t.agent_id,t.trace_id LIMIT ?""",
                          (timestamp(start)[:16], timestamp(end - .001)[:16], *args, MAX_TRACES + 1)).fetchall()
        if len(rows) > MAX_TRACES:
            raise ApiError(422, "ONLINE_WINDOW_TOO_LARGE", "时间范围内记录过多，请缩小筛选范围。")
        traces, size = [], 0
        for row in rows:
            trace = store.detail(db, (row["agent_id"], row["trace_id"]))
            if "import" in trace.get("sources", []) and (trace.get("metadata") or {}).get("operator_import") is True:
                if (trace.get("start_time") or "").startswith("2000-01-01"):
                    trace.update(start_time=None, end_time=None)
            size += len(json.dumps(trace, ensure_ascii=False).encode())
            if size > MAX_PROJECTED_BYTES:
                raise ApiError(422, "ONLINE_WINDOW_TOO_LARGE", "时间范围内证据过多，请缩小筛选范围。")
            traces.append({**trace, **dict(row)})
    for trace in traces:
        trace["spans"] = [span for span in trace["spans"] if span.get("source") in ("sdk", "import")]
    return traces


def group_tasks(traces):
    paired = sorted(((trace_stats(trace), trace) for trace in traces), key=lambda pair: pair[0]["online_execution_id"])
    for identity, rows in groupby(paired, key=lambda pair: pair[0]["online_execution_id"]):
        group = list(rows)
        yield identity, [pair[0] for pair in group], [pair[1] for pair in group]


def health(rows, seconds):
    total = len(rows)
    status = Counter(row["status"] for row in rows)
    success = status["ok"]
    failures = status["error"] + status["timeout"] + status["cancelled"]
    known = success + failures
    durations = [row["duration"] for row in rows]
    currency = {row["currency"] for row in rows if row["cost"] is not None}
    costs = [row["cost"] for row in rows] if len(currency) == 1 else []
    return {"count": total, "success_rate": measure([1] * success + [0] * failures, total),
            "failure_rate": measure([1] * failures + [0] * success, total), "known_status": known,
            "failure_count": failures, "throughput": total / seconds, "timeout_count": status["timeout"],
            "exceptions": dict(Counter(row["exception"] for row in rows if row["exception"])),
            "average_duration": measure(durations, total),
            **{name: measure(durations, total, lambda values: percentile(values, fraction))
               for name, fraction in (("p50", .5), ("p95", .95), ("p99", .99))},
            "tokens": measure([row["tokens"] for row in rows], total, sum),
            "average_tokens": measure([row["tokens"] for row in rows], total),
            "average_cost": measure(costs, total), "cost": measure(costs, total, sum),
            "currency": next(iter(currency)) if len(currency) == 1 else None}


def evidence_ref(row, span_id=None, source=None):
    return {"agent_id": row["agent_id"], "trace_id": row["trace_id"], "span_id": span_id, "source": source}


def monitoring(rows, start, end, grain, filters):
    seconds = end - start
    total = len(rows)
    complete = sum(row["collection_status"] in OBSERVED for row in rows)
    outcomes = defaultdict(set)
    for row in rows:
        if row["task_outcome"]:
            outcomes[row["online_execution_id"]].add(row["task_outcome"])
    verified = [next(iter(states)) == "completed" for states in outcomes.values() if len(states) == 1]
    by_agent = defaultdict(list)
    by_part = {kind: defaultdict(list) for kind in ("model", "skill", "tool")}
    trend = defaultdict(list)
    for row in rows:
        by_agent[(row["agent_id"], row["agent_version"])].append(row)
        trend[int(row["time"] // grain) * grain].append(row)
        for part in row["parts"]:
            kind = part["kind"]
            if kind not in filters or filters[kind] == part["name"]:
                by_part[kind][part["name"]].append({**part, "ref": evidence_ref(row, part["span_id"], part["source"])})
    return {
        "overview": {**health(rows, seconds), "task_count": len({row["online_execution_id"] for row in rows}),
                     "completion_rate": rate(sum(verified), len(verified)), "verifiable_tasks": len(verified),
                     "duplicate_upload_records": sum(row["duplicates"] for row in rows),
                     "conflicting_batches": sum(row["conflicts"] for row in rows), "active_agents": len({row["agent_id"] for row in rows}),
                     "task_types": dict(Counter(row["task_type"] or "未知" for row in rows)),
                     "span_count": sum(row["span_count"] for row in rows),
                     "complete_rate": rate(complete, total), "partial_rate": rate(
                         sum(row["collection_status"] in {"collecting", "partial"} for row in rows), total),
                     "collection_coverage": None, "missing": dict(Counter(field for row in rows for field in row["missing"])),
                     "report_delay_ms": measure([row["delay_ms"] for row in rows], total)},
        "agents": [{"agent_id": key[0], "agent_version": key[1], **health(group, seconds),
                    "trace_refs": [evidence_ref(row) for row in group[-5:]]}
                   for key, group in sorted(by_agent.items(), key=lambda pair: (pair[0][0], pair[0][1] or ""))],
        **{f"{kind}s": [{"name": name, **health(group, seconds),
                        "input_tokens": measure([row["input_tokens"] for row in group], len(group), sum),
                        "output_tokens": measure([row["output_tokens"] for row in group], len(group), sum),
                        "trace_refs": [row["ref"] for row in group[-5:]]}
                       for name, group in sorted(groups.items())]
           for kind, groups in by_part.items()},
        "series": [{"time": timestamp(time), **health(trend[time], min(time + grain, end) - max(time, start))}
                   for time in range(int(start // grain) * grain, math.ceil(end / grain) * grain, grain)],
        "anomalies": [{"status": row["status"], "exception": row["exception"], "collection_status": row["collection_status"],
                       **evidence_ref(row)} for row in reversed(rows)
                      if row["status"] not in {None, "ok"} or row["collection_status"] == "partial"][:25],
    }
