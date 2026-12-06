"""Manual tracing for synchronous and asynchronous Python functions."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import wraps
import inspect
from time import perf_counter_ns
from urllib.parse import urlsplit
from uuid import uuid4

from .context import TraceContext, TraceScope, utc_now
from .exporter import Exporter, ExportStats
from .processor import Processor
from .schema import (
    MAX_EVENTS, MAX_FIELD_BYTES, RUN_HEADER, SCHEMA_VERSION, TRACE_HEADER, TRACE_PATH,
    TRIAL_HEADER, encode, validate_correlation, validate_id, validate_text, validate_trace,
)

_SUPPRESSED = object()
_DEFAULT_WAIT = 5.0
_CONTEXT_HEADERS = {name.lower() for name in (RUN_HEADER, TRIAL_HEADER, TRACE_HEADER)}


@dataclass(frozen=True)
class _Frame:
    scope: TraceScope
    context: TraceContext


@dataclass
class _Call:
    frame: _Frame
    token: object
    annotations_token: object
    owns_trace: bool
    span: dict
    started: int


def _integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Expected an integer between {minimum} and {maximum}")


def _seconds(value, *, positive=False):
    if type(value) not in (int, float) or not 0 <= value <= 86400 or (positive and not value):
        raise ValueError("Invalid timeout or interval in seconds")


def _endpoint(value):
    if not isinstance(value, str) or any(character.isspace() or not character.isprintable() for character in value):
        raise ValueError("Invalid Collector endpoint")
    endpoint = urlsplit(value)
    if (endpoint.scheme not in ("http", "https") or not endpoint.hostname
            or endpoint.username is not None or endpoint.password is not None
            or endpoint.path not in ("", "/", TRACE_PATH) or endpoint.query or endpoint.fragment):
        raise ValueError("Expected a Collector origin or full /api/v1/traces URL")
    if endpoint.port == 0:
        raise ValueError("Invalid Collector port")
    return endpoint


def _failure_status(exc):
    return "cancelled" if isinstance(exc, asyncio.CancelledError) else "error"


class Client:
    """Collect and export spans without relying on an Agent framework."""

    def __init__(self, endpoint=None, api_key=None, *, agent_id, agent_version=None,
                 enabled=True, capture_input=False, capture_output=False, capture_error=False,
                 timeout=2.0, queue_size=1024, batch_size=32, flush_interval=0.5, max_retries=2,
                 retry_backoff=0.1, max_field_bytes=8192, field_processor=None):
        validate_id(agent_id)
        if agent_version is not None:
            validate_text(agent_version)
        for switch in (enabled, capture_input, capture_output, capture_error):
            if type(switch) is not bool:
                raise ValueError("Collection switches must be booleans")
        _seconds(timeout, positive=True)
        _seconds(flush_interval)
        _seconds(retry_backoff)
        _integer(queue_size, 1, 65536)
        _integer(batch_size, 1, MAX_EVENTS)
        _integer(max_retries, 0, 5)
        _integer(max_field_bytes, 128, MAX_FIELD_BYTES)
        if field_processor is not None and not callable(field_processor):
            raise ValueError("field_processor must be callable")
        self._agent_id = agent_id
        self._agent_version = agent_version
        self._capture_input = capture_input
        self._capture_output = capture_output
        self._capture_error = capture_error
        self._frame = ContextVar("project_b_trace_frame", default=None)
        self._annotations = ContextVar("project_b_span_annotations", default=None)
        self._processing = ContextVar("project_b_trace_processing", default=False)
        self._processor = Processor(api_key, max_field_bytes, field_processor)
        self._exporter = None
        self._closed = False
        if enabled:
            if (not isinstance(api_key, str) or not 0 < len(api_key) <= 1024
                    or not all(33 <= ord(character) <= 126 for character in api_key)):
                raise ValueError("A printable ASCII Collector API key is required")
            self._exporter = Exporter(
                _endpoint(endpoint), api_key, timeout=timeout, queue_size=queue_size, batch_size=batch_size,
                flush_interval=flush_interval, max_retries=max_retries, retry_backoff=retry_backoff,
            )

    @property
    def stats(self):
        if self._exporter is None:
            return ExportStats(0, 0, 0, 0)
        return self._exporter.stats

    def flush(self, timeout=_DEFAULT_WAIT):
        """Wait for records queued before this call to finish their send attempts."""
        _seconds(timeout)
        return self._exporter is None or self._exporter.flush(timeout)

    def close(self, timeout=_DEFAULT_WAIT):
        """Stop collecting and wait up to timeout seconds for the worker to drain."""
        _seconds(timeout)
        self._closed = True
        return self._exporter is None or self._exporter.close(timeout)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def current_context(self):
        frame = self._frame.get()
        return frame.context if isinstance(frame, _Frame) else None

    def set_span_metadata(self, values):
        """Merge explicitly supplied metadata into the current span."""
        frame = self._frame.get()
        if not isinstance(frame, _Frame) or frame.context.span_id is None or self._processing.get():
            return
        token = self._processing.set(True)
        try:
            annotations = self._annotations.get()
            if annotations is not None and isinstance(values, dict):
                clean = self._processor.normalize(values)
                self._annotations.set(self._processor.normalize({**annotations, **clean}))
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            self._processing.reset(token)

    def trace_context_from_headers(self, headers, *, metadata=None):
        """Use the protocol's case-insensitive Run, Trial and Trace headers."""
        try:
            values = {}
            for key, value in headers.items():
                key = key.lower()
                if key in _CONTEXT_HEADERS:
                    if key in values or value is None:
                        raise ValueError("Ambiguous context header")
                    values[key] = value
            get = values.get
            return self.trace_context(run_id=get(RUN_HEADER.lower()), trial_id=get(TRIAL_HEADER.lower()),
                                      trace_id=get(TRACE_HEADER.lower()), metadata=metadata)
        except (Exception, asyncio.CancelledError):
            return self.trace_context(trace_id="", metadata=metadata)

    @contextmanager
    def trace_context(self, *, run_id=None, trial_id=None, trace_id=None, metadata=None):
        """Create an explicit trace scope. Malformed context suppresses tracing within the scope."""
        if self._exporter is None or self._closed or self._processing.get():
            yield None
            return
        frame = _SUPPRESSED
        token = self._processing.set(True)
        try:
            frame = self._new_frame(run_id, trial_id, trace_id, metadata)
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            self._processing.reset(token)
        reset = self._frame.set(frame)
        status = "ok"
        try:
            yield self.current_context()
        except BaseException as exc:
            status = _failure_status(exc)
            raise
        finally:
            self._frame.reset(reset)
            if isinstance(frame, _Frame):
                self._end(frame.scope, status)

    def trace(self, name=None, node_type="function", *, metadata=None):
        """Instrument an ordinary function or coroutine with a completed span."""
        def decorate(function):
            try:
                span_name = getattr(function, "__qualname__", type(function).__name__)[:128] if name is None else name
                validate_text(span_name)
                validate_text(node_type)
                if inspect.isgeneratorfunction(function) or inspect.isasyncgenfunction(function):
                    return function
                signature = inspect.signature(function) if self._capture_input else None
            except (Exception, asyncio.CancelledError):
                return function

            if inspect.iscoroutinefunction(function):
                @wraps(function)
                async def async_wrapper(*args, **kwargs):
                    call = self._begin(span_name, node_type, signature, args, kwargs)
                    try:
                        result = await function(*args, **kwargs)
                    except BaseException as exc:
                        self._finish(call, metadata, exc=exc)
                        raise
                    self._finish(call, metadata, result=result)
                    return result
                return async_wrapper

            @wraps(function)
            def sync_wrapper(*args, **kwargs):
                call = self._begin(span_name, node_type, signature, args, kwargs)
                try:
                    result = function(*args, **kwargs)
                except BaseException as exc:
                    self._finish(call, metadata, exc=exc)
                    raise
                self._finish(call, metadata, result=result)
                return result
            return sync_wrapper
        return decorate

    def _new_frame(self, run_id, trial_id, trace_id, metadata):
        validate_correlation(run_id, trial_id, trace_id)
        trace_id = uuid4().hex if trace_id is None else trace_id
        context = TraceContext(self._agent_id, run_id, trial_id, trace_id)
        envelope = {"schema_version": SCHEMA_VERSION, "agent_id": self._agent_id, "trace_id": trace_id}
        if self._agent_version is not None:
            envelope["agent_version"] = self._agent_version
        if run_id is not None:
            envelope.update(run_id=run_id, trial_id=trial_id)
        if metadata is not None:
            envelope["metadata"] = self._processor.field("trace.metadata", metadata, object_only=True)
        return _Frame(TraceScope(envelope), context)

    def _begin(self, name, node_type, signature, args, kwargs):
        if self._exporter is None or self._closed or self._processing.get():
            return None
        previous = self._frame.get()
        if previous is _SUPPRESSED:
            return None
        token = self._processing.set(True)
        try:
            owner = previous is None
            parent = self._new_frame(None, None, None, None) if owner else previous
            context = replace(parent.context, span_id=uuid4().hex, parent_span_id=parent.context.span_id)
            span = {"span_id": context.span_id, "parent_span_id": context.parent_span_id,
                    "name": name, "type": node_type}
            if signature is not None:
                try:
                    span["input"] = self._processor.field("span.input", dict(signature.bind(*args, **kwargs).arguments))
                except (Exception, asyncio.CancelledError):
                    pass
            span["start_time"] = utc_now()
            started = perf_counter_ns()
            if not parent.scope.start_span():
                return None
            frame = _Frame(parent.scope, context)
            return _Call(frame, self._frame.set(frame), self._annotations.set({}), owner, span, started)
        except (Exception, asyncio.CancelledError):
            return None
        finally:
            self._processing.reset(token)

    def _finish(self, call, metadata, *, result=None, exc=None):
        if call is None:
            return
        token = self._processing.set(True)
        status = "ok" if exc is None else _failure_status(exc)
        try:
            span = call.span
            span.update(end_time=max(span["start_time"], utc_now()),
                        duration_ms=(perf_counter_ns() - call.started) / 1_000_000, status=status)
            if exc is None and self._capture_output:
                span["output"] = self._processor.field("span.output", result)
            if exc is not None and self._capture_error:
                error = {"type": type(exc).__name__}
                try:
                    error["message"] = str(exc)
                except (Exception, asyncio.CancelledError):
                    pass
                span["error"] = self._processor.field("span.error", error, object_only=True)
            annotations = self._annotations.get()
            if metadata is not None or annotations:
                base = self._processor.normalize(metadata) if metadata is not None else {}
                if not isinstance(base, dict):
                    base = {"_trace_sdk": "unsupported"}
                span["metadata"] = self._processor.field(
                    "span.metadata", {**base, **annotations}, object_only=True,
                )
            self._submit(call.frame.scope, [span])
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            self._processing.reset(token)
            self._frame.reset(call.token)
            self._annotations.reset(call.annotations_token)
            if call.owns_trace:
                self._end(call.frame.scope, status)

    def _end(self, scope, status):
        try:
            self._submit(scope, [], end=scope.finish(status))
        except (Exception, asyncio.CancelledError):
            pass

    def _submit(self, scope, spans, **extra):
        event = {**scope.envelope, "spans": spans, **extra}
        validate_trace(event)
        self._exporter.submit(encode(event))
