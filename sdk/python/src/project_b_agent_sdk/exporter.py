"""Bounded in-memory queue and background HTTP export."""

from collections import deque
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from socket import SHUT_RDWR
from ssl import SSLCertVerificationError
from threading import Condition, Thread, Timer
from time import monotonic, sleep

from .schema import MAX_REQUEST_BYTES, TRACE_PATH

_PREFIX = b'{"traces":['
_SUFFIX = b']}'
_RETRYABLE = {408, 429}


def _stop_stream(stream):
    try:
        stream.shutdown(SHUT_RDWR)
    except OSError:
        pass


@dataclass(frozen=True)
class ExportStats:
    accepted: int
    sent: int
    failed: int
    dropped: int


class Exporter:
    def __init__(self, endpoint, api_key, *, timeout, queue_size, batch_size, flush_interval,
                 max_retries, retry_backoff):
        self.endpoint = endpoint
        self.headers = {"Content-Type": "application/json", "Accept": "application/json",
                        "X-API-Key": api_key, "Connection": "close"}
        self.timeout = timeout
        self.queue_size = queue_size
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self.condition = Condition()
        self.queue = deque()
        self.worker = None
        self.closing = False
        self.accepted = self.sent = self.failed = self.dropped = self.flush_through = 0

    @property
    def stats(self):
        with self.condition:
            return ExportStats(self.accepted, self.sent, self.failed, self.dropped)

    def submit(self, payload):
        with self.condition:
            if self.closing or len(self.queue) >= self.queue_size:
                self.dropped += 1
                return
            if self.worker is None:
                worker = Thread(target=self._run, name="project-b-trace-exporter", daemon=True)
                try:
                    worker.start()
                except RuntimeError:
                    self.dropped += 1
                    return
                self.worker = worker
            self.queue.append((monotonic(), payload))
            self.accepted += 1
            self.condition.notify_all()

    def flush(self, timeout):
        with self.condition:
            target = self.accepted
            self.flush_through = max(self.flush_through, target)
            self.condition.notify_all()
            return self.condition.wait_for(lambda: self.sent + self.failed >= target, timeout)

    def close(self, timeout):
        with self.condition:
            self.closing = True
            self.condition.notify_all()
            worker = self.worker
        if worker is None:
            return True
        worker.join(timeout)
        return not worker.is_alive()

    def _next_batch(self):
        with self.condition:
            while True:
                if not self.queue:
                    if self.closing:
                        return []
                    self.condition.wait()
                    continue
                queued_at = self.queue[0][0]
                remaining = queued_at + self.flush_interval - monotonic()
                if (self.closing or self.flush_through > self.sent + self.failed
                        or len(self.queue) >= self.batch_size or remaining <= 0):
                    break
                self.condition.wait(remaining)

            batch = []
            size = len(_PREFIX) + len(_SUFFIX)
            while self.queue and len(batch) < self.batch_size:
                _, payload = self.queue[0]
                next_size = size + len(payload) + bool(batch)
                if next_size > MAX_REQUEST_BYTES:
                    break
                self.queue.popleft()
                batch.append(payload)
                size = next_size
            return batch

    def _run(self):
        while batch := self._next_batch():
            try:
                delivered = self._send(_PREFIX + b",".join(batch) + _SUFFIX)
            except Exception:
                delivered = False
            with self.condition:
                if delivered:
                    self.sent += len(batch)
                else:
                    self.failed += len(batch)
                self.condition.notify_all()

    def _send(self, body):
        for attempt in range(self.max_retries + 1):
            try:
                status = self._post(body)
            except SSLCertVerificationError:
                return False
            except (OSError, HTTPException):
                # The server may have accepted the body before the connection failed.
                status = 503
            if status == 200:
                return True
            if not (status in _RETRYABLE or 500 <= status < 600):
                return False
            if attempt < self.max_retries:
                sleep(min(self.retry_backoff * 2 ** attempt, 2.0))
        return False

    def _post(self, body):
        connection_type = HTTPSConnection if self.endpoint.scheme == "https" else HTTPConnection
        with closing(connection_type(self.endpoint.hostname, self.endpoint.port,
                                     timeout=self.timeout)) as connection:
            deadline = monotonic() + self.timeout
            connection.connect()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            connection.sock.settimeout(remaining)
            timer = Timer(remaining, _stop_stream, args=(connection.sock,))
            timer.daemon = True
            timer.start()
            try:
                connection.request("POST", TRACE_PATH, body, self.headers)
                with connection.getresponse() as response:
                    return response.status
            finally:
                timer.cancel()
