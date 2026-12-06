"""Wire format and validation for Trace protocol v1."""

from datetime import datetime
import json
import math
import re

SCHEMA_VERSION = "1"
TRACE_PATH = "/api/v1/traces"
MAX_REQUEST_BYTES = 256 * 1024
MAX_SPAN_BYTES = 64 * 1024
MAX_FIELD_BYTES = 12 * 1024
MAX_EVENTS = 128
MAX_ID_LENGTH = 128

STATUS = {"ok", "error", "cancelled"}
NODE_TYPES = ("agent", "llm", "tool", "skill", "workflow", "function", "retrieval", "custom")
RUN_HEADER = "X-Project-B-Run-Id"
TRIAL_HEADER = "X-Project-B-Trial-Id"
TRACE_HEADER = "X-Project-B-Trace-Id"
IDENTIFIER = re.compile(r"[A-Za-z0-9_.:~-]+")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def reject_constant(value):
    raise ValueError("Invalid JSON number")


def validate_id(value):
    if not isinstance(value, str) or not 0 < len(value) <= MAX_ID_LENGTH or not IDENTIFIER.fullmatch(value):
        raise ValueError("Invalid identifier")


def validate_text(value):
    if not isinstance(value, str) or not 0 < len(value) <= 128 or not value.strip():
        raise ValueError("Expected a nonempty string of at most 128 characters")
    value.encode("utf-8")


def fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise ValueError("Unexpected or missing fields")


def validate_json(value, depth=0):
    if depth > 12:
        raise ValueError("JSON nesting exceeds 12 levels")
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            validate_json(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            validate_json(child, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Expected a finite JSON number")
    elif value is not None and type(value) not in (str, int, float, bool):
        raise ValueError("Expected a JSON value")


def validate_field(value, *, object_only=False):
    if object_only and not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    validate_json(value)
    if len(encode(value)) > MAX_FIELD_BYTES:
        raise ValueError("JSON field exceeds 12 KiB")


def validate_timestamp(value):
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value):
        raise ValueError("Expected UTC timestamp with milliseconds")
    datetime.fromisoformat(value[:-1] + "+00:00")


def validate_status(value):
    if not isinstance(value, str) or value not in STATUS:
        raise ValueError("Unknown execution status")


def validate_span(span):
    fields(span, ("span_id", "parent_span_id", "name", "type", "start_time", "end_time", "duration_ms", "status"),
           ("input", "output", "error", "metadata"))
    validate_id(span["span_id"])
    if span["parent_span_id"] is not None:
        validate_id(span["parent_span_id"])
        if span["parent_span_id"] == span["span_id"]:
            raise ValueError("Span cannot be its own parent")
    validate_text(span["name"])
    validate_text(span["type"])
    validate_timestamp(span["start_time"])
    validate_timestamp(span["end_time"])
    if span["end_time"] < span["start_time"]:
        raise ValueError("End time precedes start time")
    duration = span["duration_ms"]
    if type(duration) not in (int, float) or duration < 0 or (type(duration) is float and not math.isfinite(duration)):
        raise ValueError("Invalid duration")
    validate_status(span["status"])
    for field in ("input", "output", "error", "metadata"):
        if field in span:
            validate_field(span[field], object_only=field in ("error", "metadata"))
    if len(encode(span)) > MAX_SPAN_BYTES:
        raise ValueError("Span exceeds 64 KiB")


def validate_end(end):
    fields(end, ("status", "end_time", "expected_span_count"))
    validate_status(end["status"])
    validate_timestamp(end["end_time"])
    count = end["expected_span_count"]
    if type(count) is not int or count < 0:
        raise ValueError("Invalid expected span count")


def validate_correlation(run_id, trial_id, trace_id):
    if (run_id is None) != (trial_id is None):
        raise ValueError("Run ID and Trial ID must be supplied together")
    for value in (run_id, trial_id, trace_id):
        if value is not None:
            validate_id(value)


def validate_trace(trace):
    fields(trace, ("schema_version", "agent_id", "trace_id", "spans"),
           ("agent_version", "run_id", "trial_id", "metadata", "end"))
    if trace["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Unsupported schema version")
    validate_id(trace["agent_id"])
    validate_id(trace["trace_id"])
    validate_correlation(trace.get("run_id"), trace.get("trial_id"), trace["trace_id"])
    if "agent_version" in trace:
        validate_text(trace["agent_version"])
    if "metadata" in trace:
        validate_field(trace["metadata"], object_only=True)
    spans = trace["spans"]
    if not isinstance(spans, list) or len(spans) > MAX_EVENTS or (not spans and "end" not in trace):
        raise ValueError("Expected spans or an end marker")
    for span in spans:
        validate_span(span)
    if "end" in trace:
        validate_end(trace["end"])
