"""Local, in-memory reference implementation of the Project B Trace protocol."""

import argparse
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Lock

from project_b_agent_sdk.schema import (
    MAX_EVENTS, MAX_REQUEST_BYTES, TRACE_PATH, encode, fields, reject_constant, validate_trace,
)

INSPECT_PATH = "/mock/traces/"


class Conflict(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate object key")
        result[key] = value
    return result


def validate_batch(batch):
    fields(batch, ("traces",))
    traces = batch["traces"]
    if not isinstance(traces, list) or not 1 <= len(traces) <= MAX_EVENTS:
        raise ValueError("Expected a nonempty batch")
    count = 0
    for trace in traces:
        validate_trace(trace)
        count += len(trace["spans"]) + ("end" in trace)
    if count > MAX_EVENTS:
        raise ValueError("Batch exceeds record limit")


@dataclass
class _Trace:
    envelope: dict
    spans: dict = field(default_factory=dict)
    end: dict | None = None


class TraceStore:
    """Apply a batch atomically and reconstruct edges by ID on inspection."""

    def __init__(self):
        self._traces = {}
        self._lock = Lock()

    def ingest(self, batch):
        validate_batch(batch)
        accepted_spans = duplicate_spans = accepted_ends = duplicate_ends = 0
        with self._lock:
            pending = {}
            for item in batch["traces"]:
                identity = item["agent_id"], item["trace_id"]
                envelope = {key: value for key, value in item.items() if key not in ("spans", "end")}
                envelope["run_id"] = item.get("run_id")
                envelope["trial_id"] = item.get("trial_id")
                if identity not in pending:
                    stored = self._traces.get(identity)
                    pending[identity] = (_Trace(stored.envelope, stored.spans.copy(), stored.end)
                                         if stored else _Trace(envelope))
                trace = pending[identity]
                if canonical(envelope) != canonical(trace.envelope):
                    raise Conflict("Trace header differs")
                for span in item["spans"]:
                    span_id = span["span_id"]
                    if span_id in trace.spans:
                        if canonical(span) != canonical(trace.spans[span_id]):
                            raise Conflict("Span content differs")
                        duplicate_spans += 1
                    else:
                        trace.spans[span_id] = span
                        accepted_spans += 1
                if "end" in item:
                    if trace.end is None:
                        trace.end = item["end"]
                        accepted_ends += 1
                    elif trace.end == item["end"]:
                        duplicate_ends += 1
                    else:
                        raise Conflict("Trace end differs")
                if trace.end and len(trace.spans) > trace.end["expected_span_count"]:
                    raise Conflict("Trace has more spans than declared")
            self._traces.update(pending)
        return {"accepted_spans": accepted_spans, "duplicate_spans": duplicate_spans,
                "accepted_ends": accepted_ends, "duplicate_ends": duplicate_ends}

    def snapshot(self, agent_id, trace_id):
        with self._lock:
            trace = self._traces.get((agent_id, trace_id))
            if trace is None:
                return None
            spans = sorted(trace.spans.values(), key=lambda span: (span["start_time"], span["span_id"]))
            children = defaultdict(list)
            for span in spans:
                children[span["parent_span_id"]].append(span["span_id"])
            roots = children.pop(None, [])
            missing = sorted(children.keys() - trace.spans.keys())
            reachable = set()
            pending = list(roots)
            while pending:
                span_id = pending.pop()
                reachable.add(span_id)
                pending.extend(children.get(span_id, []))
            complete = (trace.end is not None and len(spans) == trace.end["expected_span_count"]
                        and len(reachable) == len(spans))
            return deepcopy({**trace.envelope, "spans": spans, "end": trace.end, "complete": complete,
                             "root_span_ids": roots, "children_by_span_id": dict(children),
                             "missing_parent_span_ids": missing})


class CollectorHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, payload):
        body = encode(payload)
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass

    def error(self, status, code, message):
        self.reply(status, {"error": {"code": code, "message": message}})

    def authorized(self):
        supplied = self.headers.get_all("X-API-Key") or []
        if len(supplied) == 1 and compare_digest(supplied[0].encode("utf-8"), self.server.api_key):
            return True
        self.error(401, "UNAUTHORIZED", "A valid X-API-Key is required.")
        return False

    def do_GET(self):
        if self.path == "/health":
            self.reply(200, {"status": "ok"})
            return
        parts = self.path.removeprefix(INSPECT_PATH).split("/")
        if not self.path.startswith(INSPECT_PATH) or len(parts) != 2:
            self.error(404, "NOT_FOUND", "Unknown resource.")
            return
        if not self.authorized():
            return
        snapshot = self.server.store.snapshot(*parts)
        if snapshot is None:
            self.error(404, "NOT_FOUND", "Trace not found.")
            return
        self.reply(200, snapshot)

    def do_POST(self):
        if self.path != TRACE_PATH:
            self.error(404, "NOT_FOUND", "Unknown resource.")
            return
        if not self.authorized():
            return
        if self.headers.get_content_type() != "application/json" or not self.headers.get("Content-Type"):
            self.error(415, "UNSUPPORTED_MEDIA_TYPE", "Expected application/json.")
            return
        lengths = self.headers.get_all("Content-Length") or []
        length = lengths[0] if len(lengths) == 1 else ""
        if not length.isascii() or not length.isdecimal() or self.headers.get("Transfer-Encoding"):
            self.error(400, "INVALID_REQUEST", "A valid Content-Length is required.")
            return
        if len(length) > 9 or int(length) > MAX_REQUEST_BYTES:
            self.error(413, "REQUEST_TOO_LARGE", "Request body exceeds 256 KiB.")
            return
        try:
            size = int(length)
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError("Truncated body")
            batch = json.loads(body.decode("utf-8"), parse_constant=reject_constant, object_pairs_hook=unique_keys)
            receipt = self.server.store.ingest(batch)
        except Conflict:
            self.error(409, "TRACE_CONFLICT", "Existing trace data conflicts with the upload.")
            return
        except (ValueError, OSError, RecursionError):
            self.error(400, "INVALID_REQUEST", "Malformed JSON or Trace v1 data.")
            return
        self.reply(200, receipt)


def create_server(port, api_key):
    if not api_key:
        raise ValueError("Set PROJECT_B_TRACE_API_KEY")
    server = ThreadingHTTPServer(("127.0.0.1", port), CollectorHandler)
    server.api_key = api_key.encode("utf-8")
    server.store = TraceStore()
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    api_key = os.environ.get("PROJECT_B_TRACE_API_KEY")
    if not api_key:
        parser.error("Set PROJECT_B_TRACE_API_KEY")
    with create_server(args.port, api_key) as server:
        print(f"Mock Trace Collector at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
