"""Connect evaluator records to a frozen Trace snapshot."""

from time import monotonic, sleep
from uuid import uuid4

from sdk.python.src.project_b_agent_sdk.schema import RUN_HEADER, TRACE_HEADER, TRIAL_HEADER

from .assertions import MISSING
from .store import ApiError
from .trace_protocol import digest, scrub


class TrialCapture:
    def __init__(self, store, plan, config, secrets, expect_sdk):
        self.store = store
        self.run_id = plan["run_id"]
        self.agent_id = config["agent_id"]
        self.version = str(config["config_version"])
        self.trial_id = store.trial(self.run_id, plan["case_id"], plan["repeat_index"], self.agent_id)
        self.secrets = tuple(secrets)
        self.expect_sdk = expect_sdk

    def headers(self, turn):
        trace_id = uuid4().hex
        self.store.reserve(self.agent_id, trace_id, self.trial_id, self.version, turn)
        return {RUN_HEADER: self.run_id, TRIAL_HEADER: self.trial_id, TRACE_HEADER: trace_id}

    def collect(self, headers, result):
        status = "failed" if result.error else "completed"
        if result.trace is not None:
            result.trace = sanitize_legacy(result.trace, self.secrets)
        self.store.legacy((self.agent_id, headers[TRACE_HEADER]), result.trace, status, self.secrets,
                          tokens=result.metrics.get("agent_tokens"), raw=result.raw_trace if result.raw_trace is not MISSING else None)

    def freeze(self, record):
        if self.expect_sdk:
            deadline = monotonic() + 0.65
            while True:
                traces = self.store.trial_traces(self.run_id, self.trial_id)
                if all("sdk" in trace["sources"] and trace["collection_status"] in {"complete", "empty"}
                       for trace in traces):
                    break
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                sleep(min(0.04, remaining))
        return bind_snapshot(record, self.store.snapshot(self.run_id, self.trial_id, seal=True))


def sanitize_legacy(events, secrets):
    """Retain the wire structure while excluding credential-bearing event identifiers."""
    safe = []
    for event in events:
        item = scrub(event, secrets)
        identifier = item.get("id")
        if identifier != event["id"]:
            item["id"] = "legacy-redacted-" + digest(event["id"])[:40]
        item["seq"] = event["seq"]
        item["type"] = item.get("type") or "custom"
        item["data"] = item.get("data", {})
        safe.append(item)
    return safe


def bind_snapshot(record, snapshot):
    traces = snapshot["traces"]
    refs, sdk_spans, legacy_refs = [], [], {}
    snapshot_id = snapshot["snapshot_id"]
    multi = len(traces) > 1
    for trace in traces:
        identity = {key: trace[key] for key in ("agent_id", "trace_id", "turn_index", "collection_status")}
        refs.append(identity)
        for span in trace["spans"]:
            reference = {"agent_id": trace["agent_id"], "trace_id": trace["trace_id"], "span_id": span["span_id"],
                         "source": span["source"], "snapshot_id": snapshot_id}
            if span["source"] == "sdk":
                sdk_spans.append({**span, "trace_ref": reference})
            elif span["source"] == "http":
                event_id = span["event_id"]
                key = f"{trace['turn_index']}:{event_id}" if multi else event_id
                legacy_refs[key] = {**reference, "field_path": "event.data"}
    states = [trace["collection_status"] for trace in traces]
    if not states or all(state == "missing" for state in states):
        state = "missing"
    elif all(state == "empty" for state in states):
        state = "empty"
    elif all(state in {"empty", "complete"} for state in states):
        state = "complete"
    else:
        state = "partial"
    return {**record, "trial_id": snapshot["trial_id"], "trace_refs": refs,
            "trace_snapshot_id": snapshot_id, "trace_collection_status": state, "trace_spans": sdk_spans,
            "trace_event_refs": legacy_refs,
            "trace_spans_complete": bool(traces) and all("sdk" in trace["sources"] and
                                                        trace["collection_status"] in {"complete", "empty"}
                                                        for trace in traces)}


def sdk_events(record, event_type):
    from .records import TRACE_FIELDS, trace_data

    if event_type not in TRACE_FIELDS:
        return []
    events = []
    for index, span in enumerate(record.get("trace_spans", [])):
        value = span.get("output")
        if span["type"] != event_type or not isinstance(value, dict):
            continue
        try:
            evidence = trace_data(event_type, value)
        except ApiError:
            continue
        events.append((evidence, f"trace_spans[{index}].output"))
    return events
