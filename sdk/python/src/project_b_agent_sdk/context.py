"""Task-local context values and trace lifetime bookkeeping."""

from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class TraceContext:
    agent_id: str
    run_id: str | None
    trial_id: str | None
    trace_id: str
    span_id: str | None = None
    parent_span_id: str | None = None


class TraceScope:
    def __init__(self, envelope):
        self.envelope = envelope
        self.lock = Lock()
        self.started = 0
        self.closed = False

    def start_span(self):
        with self.lock:
            if self.closed:
                return False
            self.started += 1
            return True

    def finish(self, status):
        with self.lock:
            self.closed = True
            return {"status": status, "end_time": utc_now(), "expected_span_count": self.started}
