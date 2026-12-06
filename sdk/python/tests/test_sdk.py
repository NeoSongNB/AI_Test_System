import asyncio
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import FrozenInstanceError
from http.client import HTTPConnection
from importlib.resources import files
import inspect
import json
from secrets import token_urlsafe
from threading import Event, Thread
from time import monotonic
import unittest

from examples.mock_collector import CollectorHandler, TraceStore, create_server
from project_b_agent_sdk import Client, RUN_HEADER, TRACE_HEADER, TRIAL_HEADER
from project_b_agent_sdk.schema import MAX_REQUEST_BYTES, TRACE_PATH, encode

KEY = token_urlsafe(24)
AGENT = "generic-agent"
TIMESTAMP = "2026-12-06T01:02:03.000Z"


def example_span(identity, parent=None):
    return {"span_id": identity, "parent_span_id": parent, "name": identity, "type": "custom.node",
            "start_time": TIMESTAMP, "end_time": TIMESTAMP, "duration_ms": 0, "status": "ok"}


def example_trace(trace_id, spans=(), *, end=None, **extra):
    trace = {"schema_version": "1", "agent_id": AGENT, "trace_id": trace_id, "spans": list(spans), **extra}
    if end is not None:
        trace["end"] = {"status": "ok", "end_time": TIMESTAMP, "expected_span_count": end}
    return trace


class RecordingHandler(CollectorHandler):
    def do_POST(self):
        server = self.server
        if server.intercept is not None and server.intercept(self):
            return
        super().do_POST()

    def reply(self, status, payload):
        if self.command == "POST":
            self.server.replies.append((status, payload))
        super().reply(status, payload)


@contextmanager
def collector(intercept=None):
    with create_server(0, KEY) as server:
        server.RequestHandlerClass = RecordingHandler
        server.intercept = intercept
        server.replies = []
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(2)


def client_for(server, **settings):
    options = {"agent_id": AGENT, "max_retries": 0, **settings}
    return Client(f"http://127.0.0.1:{server.server_port}", KEY, **options)


def request(server, method="POST", *, path=TRACE_PATH, body=b"", api_key=KEY, content_type="application/json"):
    headers = {"Content-Type": content_type}
    if api_key is not None:
        headers["X-API-Key"] = api_key
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
    try:
        connection.request(method, path, body, headers)
        with connection.getresponse() as response:
            return response.status, json.loads(response.read())
    finally:
        connection.close()


def send(server, *traces, **options):
    return request(server, body=encode({"traces": traces}), **options)


class SDKTest(unittest.TestCase):
    def test_sync_records_ordinary_values_and_preserves_identity(self):
        with collector() as server, client_for(
            server, agent_version="v2", capture_input=True, capture_output=True,
        ) as client:
            @client.trace("business", "custom.test", metadata={"stage": "sync"})
            def business(value, /, *, flags):
                self.assertEqual(inspect.signature(business), inspect.signature(business.__wrapped__))
                self.assertEqual(business.__name__, "business")
                client.set_span_metadata({"size": len(value)})
                return value, client.current_context()

            sample = [None, True, 9, 2.5, "中文", {"values": [1, 2]}]
            result, context = business(sample, flags={"dry": False})
            self.assertIs(result, sample)
            self.assertIsNone(client.current_context())
            with self.assertRaises(FrozenInstanceError):
                context.trace_id = "changed"
            self.assertTrue(client.flush())
            trace = server.store.snapshot(AGENT, context.trace_id)
            self.assertIsNone(trace["run_id"])
            self.assertIsNone(trace["trial_id"])
            self.assertTrue(trace["complete"])
            self.assertEqual(trace["agent_version"], "v2")
            span, = trace["spans"]
            self.assertEqual(span["input"], {"value": sample, "flags": {"dry": False}})
            self.assertEqual(span["output"], [sample, {"_trace_sdk": "unsupported"}])
            self.assertEqual(span["metadata"], {"stage": "sync", "size": len(sample)})
            self.assertEqual((span["name"], span["type"], span["status"]), ("business", "custom.test", "ok"))
            self.assertGreaterEqual(span["duration_ms"], 0)
            self.assertLessEqual(span["start_time"], span["end_time"])
            self.assertIsNone(span["parent_span_id"])

    def test_default_privacy_error_and_exception_identity(self):
        with collector() as server, client_for(server) as client:
            original = RuntimeError("private business text")

            @client.trace()
            def fail(payload):
                raise original

            with client.trace_context(trace_id="privacy"):
                with self.assertRaises(RuntimeError) as caught:
                    fail({"prompt": "private"})
            self.assertIs(caught.exception, original)
            self.assertTrue(client.flush())
            trace = server.store.snapshot(AGENT, "privacy")
            span, = trace["spans"]
            self.assertEqual(span["status"], "error")
            self.assertFalse({"input", "output", "error"} & span.keys())
            self.assertEqual(trace["end"]["status"], "ok")

    def test_error_status_and_message_opt_in(self):
        with collector() as server, client_for(server, capture_error=True) as client:
            @client.trace()
            def fail():
                raise LookupError("password=private; authorization=Bearer abc123")

            with self.assertRaises(LookupError):
                with client.trace_context(trace_id="error"):
                    fail()
            self.assertTrue(client.flush())
            trace = server.store.snapshot(AGENT, "error")
            self.assertEqual(trace["end"]["status"], "error")
            self.assertEqual(trace["spans"][0]["error"], {"type": "LookupError", "message": "[REDACTED]; [REDACTED]"})

    def test_nested_span_arrives_before_root_completes(self):
        with collector() as server, client_for(server, flush_interval=10) as client:
            @client.trace("third", "skill")
            def third():
                return client.current_context()

            @client.trace("second", "tool")
            def second():
                return client.current_context(), third()

            @client.trace("first", "agent")
            def first():
                root = client.current_context()
                child, leaf = second()
                self.assertTrue(client.flush())
                partial = server.store.snapshot(AGENT, root.trace_id)
                self.assertEqual(len(partial["spans"]), 2)
                self.assertEqual(partial["missing_parent_span_ids"], [root.span_id])
                self.assertFalse(partial["complete"])
                self.assertIsNone(partial["end"])
                self.assertEqual(child.parent_span_id, root.span_id)
                self.assertEqual(leaf.parent_span_id, child.span_id)
                self.assertEqual({root.trace_id, child.trace_id, leaf.trace_id}, {root.trace_id})
                return root, child, leaf

            root, child, leaf = first()
            self.assertTrue(client.flush())
            trace = server.store.snapshot(AGENT, root.trace_id)
            self.assertTrue(trace["complete"])
            self.assertEqual(trace["children_by_span_id"], {root.span_id: [child.span_id], child.span_id: [leaf.span_id]})
            self.assertEqual(trace["end"]["expected_span_count"], 3)

    def test_structured_input_normalizes_cycles_and_sensitive_credentials(self):
        def process(name, value):
            if name == "span.output":
                return {"processed": value, "refresh_token": "generated", "nested": [KEY]}
            return value

        with collector() as server, client_for(
            server, capture_input=True, capture_output=True, field_processor=process,
        ) as client:
            class Unprintable:
                def __repr__(self):
                    raise AssertionError("Opaque input must not invoke repr")

            class BusinessDictionary(dict):
                def items(self):
                    raise AssertionError("Collection must not invoke business methods")

            cycle = []
            cycle.append(cycle)
            value = BusinessDictionary(
                auth={"accessToken": "opaque-secret", "private_key": "hidden"},
                note=f"key from config {KEY}", cycle=cycle, opaque=Unprintable(),
                tuple=(None, False), nonfinite=float("inf"), invalid_utf8="\ud800",
            )

            @client.trace(metadata={"cookie": "session", "metric": 1})
            def act(value, password):
                return "answer"

            with client.trace_context(trace_id="redaction", metadata={"apiKey": KEY, "app": "example"}):
                self.assertEqual(act(value, "positional-password"), "answer")
            self.assertTrue(client.flush())
            trace = server.store.snapshot(AGENT, "redaction")
            span, = trace["spans"]
            self.assertEqual(trace["metadata"], {"apiKey": "[REDACTED]", "app": "example"})
            self.assertEqual(span["metadata"], {"cookie": "[REDACTED]", "metric": 1})
            self.assertEqual(span["input"]["password"], "[REDACTED]")
            self.assertEqual(span["input"]["value"]["cycle"], [{"_trace_sdk": "cycle"}])
            self.assertEqual(span["input"]["value"]["opaque"], {"_trace_sdk": "unsupported"})
            self.assertEqual(span["input"]["value"]["nonfinite"], {"_trace_sdk": "unsupported"})
            self.assertEqual(span["input"]["value"]["tuple"], [None, False])
            self.assertEqual(span["output"], {"processed": "answer", "refresh_token": "[REDACTED]",
                                              "nested": ["[REDACTED]"]})
            for secret in (KEY, "opaque-secret", "hidden", "positional-password", "generated"):
                self.assertNotIn(secret, encode(trace).decode("utf-8"))

    def test_legal_json_outputs_include_null_arrays_and_scalars(self):
        values = [None, False, 0, -2.25, "", "中文", [], [None], {}, {"any": [1, "x"]}, 2 ** 512]
        with collector() as server, client_for(server, capture_output=True) as client:
            @client.trace()
            def identity(value):
                return value

            for index, value in enumerate(values):
                with client.trace_context(trace_id=f"json-{index}"):
                    self.assertIs(identity(value), value)
            self.assertTrue(client.flush())
            for index, value in enumerate(values):
                trace = server.store.snapshot(AGENT, f"json-{index}")
                self.assertEqual(trace["spans"][0]["output"], value)

    def test_truncation_and_callback_failure_are_safe(self):
        def process(name, value):
            if name == "span.input":
                value.clear()
                raise RuntimeError("callback error")
            if name == "span.metadata":
                raise asyncio.CancelledError
            return value

        with collector() as server, client_for(
            server, capture_input=True, capture_output=True, max_field_bytes=128, field_processor=process,
        ) as client:
            data = {"notes": "x" * 4000}

            @client.trace(metadata={"applies": True})
            def action(data, idx):
                return {"idx": idx, **data}

            with client.trace_context(trace_id="bounds"):
                self.assertEqual(action(data, 1), {"idx": 1, **data})
                self.assertEqual(action({"value": "short"}, 2), {"idx": 2, "value": "short"})
            self.assertTrue(client.flush())
            spans = server.store.snapshot(AGENT, "bounds")["spans"]
            small = next(span for span in spans if span["output"].get("idx") == 2)
            large = next(span for span in spans if span is not small)
            self.assertEqual(small["input"], {"data": {"value": "short"}, "idx": 2})
            self.assertEqual(small["metadata"], {"applies": True})
            self.assertEqual(large["input"], {"_trace_sdk": "truncated"})
            self.assertEqual(large["output"], {"_trace_sdk": "truncated"})

    def test_disabled_invalid_context_and_closed_client_preserve_business(self):
        with collector() as server, client_for(server) as client:
            disabled = Client(agent_id="disabled", enabled=False)

            @disabled.trace()
            def no_trace():
                return disabled.current_context()

            self.assertIsNone(no_trace())
            self.assertTrue(disabled.flush())
            self.assertTrue(disabled.close())
            self.assertEqual(disabled.stats.accepted, 0)

            @client.trace()
            def action():
                return client.current_context()

            for headers in ({RUN_HEADER: "orphan-run"}, {TRACE_HEADER: ""}, {TRACE_HEADER: "one", TRACE_HEADER.lower(): "two"}):
                with client.trace_context_from_headers(headers) as context:
                    self.assertIsNone(context)
                    self.assertIsNone(action())
            self.assertTrue(client.close())
            self.assertIsNone(action())
            self.assertEqual(server.replies, [])

    def test_offline_scope_restores_online_context_after_nested_override(self):
        with collector() as server, client_for(server, capture_output=True) as client:
            @client.trace("main")
            def action():
                before = client.current_context()
                with client.trace_context_from_headers(
                    {RUN_HEADER.lower(): "run-1", TRIAL_HEADER.upper(): "trial-2", TRACE_HEADER: "external-trace"},
                    metadata={"suite": "sample"},
                ):
                    offline = helper()
                self.assertIs(client.current_context(), before)
                return before, offline

            @client.trace("helper")
            def helper():
                return client.current_context()

            online, offline = action()
            self.assertTrue(client.flush())
            evaluation = server.store.snapshot(AGENT, offline.trace_id)
            self.assertEqual((offline.run_id, offline.trial_id, offline.trace_id), ("run-1", "trial-2", "external-trace"))
            self.assertEqual((evaluation["run_id"], evaluation["trial_id"]), ("run-1", "trial-2"))
            self.assertTrue(evaluation["complete"])
            self.assertEqual(evaluation["metadata"], {"suite": "sample"})
            self.assertIsNone(evaluation["spans"][0]["parent_span_id"])
            self.assertIsNone(server.store.snapshot(AGENT, online.trace_id)["run_id"])

    def test_wrapper_preserves_invalid_arguments(self):
        with collector() as server, client_for(server, capture_input=True) as client:
            @client.trace()
            def requires(value):
                return value

            with self.assertRaises(TypeError):
                requires()
            self.assertTrue(client.flush())
            self.assertEqual(client.stats.sent, 2)

    def test_callback_can_call_traced_function_without_recording_recursively(self):
        auxiliary = None

        def process(name, value):
            auxiliary()
            return value

        with collector() as server, client_for(server, capture_output=True, field_processor=process) as client:
            @client.trace()
            def callbacks_are_suppressed():
                return client.current_context()

            auxiliary = callbacks_are_suppressed

            @client.trace()
            def action():
                return "value"

            with client.trace_context(trace_id="processor"):
                self.assertEqual(action(), "value")
            self.assertTrue(client.flush())
            trace = server.store.snapshot(AGENT, "processor")
            self.assertEqual(len(trace["spans"]), 1)
            self.assertTrue(trace["complete"])

    def test_packaged_schemas_available(self):
        schemas = files("project_b_agent_sdk").joinpath("schemas")
        for name in ("trace", "span", "batch"):
            schema = json.loads(schemas.joinpath(f"{name}-v1.json").read_text(encoding="utf-8"))
            self.assertEqual(schema["type"], "object")


class AsyncSDKTest(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_traces_and_sibling_metadata_are_isolated(self):
        with collector() as server, client_for(server, capture_output=True) as client:
            all_started = asyncio.Event()
            seen = []

            @client.trace("child", "tool")
            async def child(label):
                start = client.current_context()
                client.set_span_metadata({"label": label})
                seen.append(start)
                if len(seen) == 4:
                    all_started.set()
                await all_started.wait()
                self.assertIs(start, client.current_context())
                return start

            async def uninstrumented_task():
                client.set_span_metadata({"private_to_task": True})

            @client.trace("root", "workflow")
            async def root(label):
                before = client.current_context()
                await asyncio.create_task(uninstrumented_task())
                children = await asyncio.gather(child(label + "1"), child(label + "2"))
                self.assertIs(client.current_context(), before)
                return before, children

            self.assertTrue(inspect.iscoroutinefunction(root))
            result = await asyncio.wait_for(asyncio.gather(root("a"), root("b")), 2)
            self.assertIsNone(client.current_context())
            self.assertTrue(await asyncio.to_thread(client.flush))
            first, second = result
            self.assertNotEqual(first[0].trace_id, second[0].trace_id)
            self.assertEqual(len({span.span_id for span in seen}), 4)
            for label, (context, children) in zip(("a", "b"), result):
                self.assertTrue(all(child.parent_span_id == context.span_id for child in children))
                self.assertTrue(all(child.trace_id == context.trace_id for child in children))
                trace = server.store.snapshot(AGENT, context.trace_id)
                self.assertTrue(trace["complete"])
                self.assertEqual(
                    {span["metadata"]["label"] for span in trace["spans"] if span["name"] == "child"},
                    {label + "1", label + "2"},
                )
                root_span = next(span for span in trace["spans"] if span["name"] == "root")
                self.assertNotIn("metadata", root_span)

    async def test_cancellation_and_async_exception_propagate(self):
        with collector() as server, client_for(server) as client:
            running = asyncio.Event()
            original = ValueError("async error")

            @client.trace("failure")
            async def fail():
                raise original

            @client.trace("pending")
            async def pending():
                running.set()
                await asyncio.Event().wait()

            with self.assertRaises(ValueError) as raised:
                with client.trace_context(trace_id="async-error"):
                    await fail()
            self.assertIs(raised.exception, original)
            with client.trace_context(trace_id="cancel"):
                task = asyncio.create_task(pending())
                await asyncio.wait_for(running.wait(), 2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertTrue(await asyncio.to_thread(client.flush))
            self.assertEqual(server.store.snapshot(AGENT, "async-error")["end"]["status"], "error")
            self.assertEqual(server.store.snapshot(AGENT, "cancel")["spans"][0]["status"], "cancelled")

    async def test_ended_trace_accepts_late_span_that_started_inside_scope(self):
        with collector() as server, client_for(server) as client:
            entered = asyncio.Event()
            release = asyncio.Event()

            @client.trace()
            async def delayed():
                entered.set()
                await release.wait()

            with client.trace_context(trace_id="late"):
                task = asyncio.create_task(delayed())
                await asyncio.wait_for(entered.wait(), 2)
            self.assertTrue(await asyncio.to_thread(client.flush))
            partial = server.store.snapshot(AGENT, "late")
            self.assertFalse(partial["complete"])
            self.assertEqual(partial["end"]["expected_span_count"], 1)
            release.set()
            await task
            self.assertTrue(await asyncio.to_thread(client.flush))
            self.assertTrue(server.store.snapshot(AGENT, "late")["complete"])


class HTTPTest(unittest.TestCase):
    def test_worker_batches_across_traces_and_flushes_small_batch(self):
        with collector() as server, client_for(server, batch_size=30, flush_interval=60) as client:
            @client.trace()
            def action(value):
                return value

            for index in range(4):
                self.assertEqual(action(index), index)
            self.assertTrue(client.flush())
            self.assertEqual(server.replies, [(200, {"accepted_spans": 4, "duplicate_spans": 0,
                                                     "accepted_ends": 4, "duplicate_ends": 0})])
            self.assertEqual(client.stats.sent, 8)
            self.assertTrue(client.close())
            self.assertTrue(client.close())

    def test_worker_sends_periodically_without_flush(self):
        sent = Event()

        def observe(handler):
            sent.set()
            return False

        with collector(observe) as server, client_for(server, batch_size=32, flush_interval=0.02) as client:
            @client.trace()
            def action():
                return True

            self.assertTrue(action())
            self.assertTrue(sent.wait(2))
            self.assertTrue(client.flush())
            self.assertEqual(client.stats.sent, 2)

    def test_byte_limit_splits_batch_without_losing_data(self):
        sizes = []

        def observe(handler):
            sizes.append(int(handler.headers["Content-Length"]))
            return False

        with collector(observe) as server, client_for(
            server, batch_size=128, flush_interval=60, capture_output=True, max_field_bytes=12288,
        ) as client:
            @client.trace()
            def big():
                return ["中" * 1200] * 3

            for _ in range(32):
                big()
            self.assertTrue(client.flush())
            self.assertGreater(len(sizes), 1)
            self.assertLessEqual(max(sizes), MAX_REQUEST_BYTES)
            self.assertEqual(client.stats.sent, 64)

    def test_timeout_retry_reuses_exact_bytes_and_deduplicates(self):
        first = Event()
        release = Event()
        attempts = []
        receipts = []

        def intercept(handler):
            payload = handler.rfile.read(int(handler.headers["Content-Length"]))
            attempts.append(payload)
            receipt = handler.server.store.ingest(json.loads(payload))
            receipts.append(receipt)
            if len(attempts) == 1:
                first.set()
                release.wait(2)
            handler.reply(200, receipt)
            return True

        with collector(intercept) as server, client_for(
            server, timeout=0.2, max_retries=1, retry_backoff=0, flush_interval=60,
        ) as client:
            @client.trace()
            def action():
                return "finished"

            with client.trace_context(trace_id="retry"):
                self.assertEqual(action(), "finished")
            try:
                self.assertFalse(client.flush(0.02))
                self.assertTrue(first.wait(2))
                self.assertTrue(client.flush(2))
                self.assertEqual(len(attempts), 2)
                self.assertEqual(attempts[0], attempts[1])
                self.assertEqual(receipts[0]["accepted_spans"], 1)
                self.assertEqual(receipts[1]["duplicate_spans"], 1)
                self.assertEqual(receipts[1]["duplicate_ends"], 1)
                self.assertEqual(client.stats.sent, 2)
                self.assertTrue(server.store.snapshot(AGENT, "retry")["complete"])
            finally:
                release.set()

    def test_retryable_http_failure_uses_limited_attempts(self):
        statuses = iter((429, 503, 503))
        attempts = []

        def intercept(handler):
            attempts.append(handler.rfile.read(int(handler.headers["Content-Length"])))
            handler.error(next(statuses), "TEMPORARY", "Local test")
            return True

        with collector(intercept) as server, client_for(
            server, max_retries=2, retry_backoff=0.025, flush_interval=60,
        ) as client:
            @client.trace()
            def action():
                return 7

            self.assertEqual(action(), 7)
            started = monotonic()
            self.assertTrue(client.flush())
            self.assertGreaterEqual(monotonic() - started, 0.06)
            self.assertEqual(len(attempts), 3)
            self.assertEqual(len(set(attempts)), 1)
            self.assertEqual((client.stats.sent, client.stats.failed), (0, 2))

    def test_unauthorized_is_not_retried(self):
        with collector() as server, Client(
            f"http://127.0.0.1:{server.server_port}{TRACE_PATH}", token_urlsafe(16),
            agent_id=AGENT, max_retries=2, flush_interval=30,
        ) as client:
            @client.trace()
            def action():
                return "returned"

            self.assertEqual(action(), "returned")
            self.assertTrue(client.flush())
            self.assertEqual([status for status, _ in server.replies], [401])
            self.assertEqual(client.stats.failed, 2)

    def test_redirect_is_not_followed(self):
        redirected = []

        def redirect(handler):
            handler.send_response(307)
            handler.send_header("Location", "/wrong")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            redirected.append(handler.path)
            return True

        with collector(redirect) as server, client_for(server, max_retries=2, flush_interval=30) as client:
            @client.trace()
            def action():
                pass

            action()
            self.assertTrue(client.flush())
            self.assertEqual(redirected, [TRACE_PATH])
            self.assertEqual(client.stats.failed, 2)

    def test_queue_capacity_drops_new_records_while_worker_is_busy(self):
        started = Event()
        release = Event()
        requests = []

        def intercept(handler):
            requests.append(handler.path)
            if len(requests) == 1:
                started.set()
                release.wait(3)
            return False

        with collector(intercept) as server, client_for(server, batch_size=1, queue_size=2, timeout=3) as client:
            @client.trace()
            def action(number):
                return number

            try:
                self.assertEqual(action(0), 0)
                self.assertTrue(started.wait(2))
                prior = client.stats.accepted
                for index in range(1, 15):
                    self.assertEqual(action(index), index)
                self.assertLessEqual(client.stats.accepted - prior, 2)
                self.assertGreater(client.stats.dropped, 0)
                self.assertFalse(client.close(0.02))
            finally:
                release.set()
            self.assertTrue(client.close(2))
            self.assertEqual(len(requests), client.stats.sent)

    def test_worker_closes_and_exports_queued_records_without_explicit_flush(self):
        with collector() as server:
            with client_for(server, flush_interval=60) as client:
                @client.trace()
                def action():
                    return None

                with client.trace_context(trace_id="close"):
                    action()
            self.assertTrue(server.store.snapshot(AGENT, "close")["complete"])

    def test_mock_ingests_out_of_order_and_conflicts_are_atomic(self):
        with collector() as server:
            root = example_span("parent")
            child = example_span("child", "parent")
            end = example_trace("unordered", end=2)
            self.assertEqual(send(server, end)[0], 200)
            self.assertEqual(send(server, example_trace("unordered", [child]))[0], 200)
            path = "/mock/traces/generic-agent/unordered"
            status, trace = request(server, "GET", path=path)
            self.assertEqual(status, 200)
            self.assertFalse(trace["complete"])
            self.assertEqual(trace["missing_parent_span_ids"], ["parent"])
            self.assertEqual(send(server, example_trace("unordered", [root]))[0], 200)
            trace = request(server, "GET", path=path)[1]
            self.assertTrue(trace["complete"])
            self.assertEqual(trace["root_span_ids"], ["parent"])
            self.assertEqual(trace["children_by_span_id"], {"parent": ["child"]})
            receipt = send(server, example_trace("unordered", [child, root]), end)[1]
            self.assertEqual((receipt["duplicate_spans"], receipt["duplicate_ends"]), (2, 1))
            changed = deepcopy(root)
            changed["name"] = "conflict"
            status, reply = send(server, example_trace("new", [root]), example_trace("unordered", [changed]))
            self.assertEqual((status, reply["error"]["code"]), (409, "TRACE_CONFLICT"))
            self.assertIsNone(server.store.snapshot(AGENT, "new"))

    def test_mock_rejects_malformed_requests_and_oversize_payloads(self):
        with collector() as server:
            self.assertEqual(request(server, body=b"{}", api_key=None)[0], 401)
            self.assertEqual(request(server, body=b"{}", content_type="text/plain")[0], 415)
            self.assertEqual(request(server, body=b'{"traces":[],"traces":[]}')[0], 400)
            self.assertEqual(request(server, body=b"x" * (MAX_REQUEST_BYTES + 1))[0], 413)
            self.assertEqual(send(server, example_trace("no-trial", [example_span("a")], run_id="run"))[0], 400)
            invalid = example_span("a")
            invalid["duration_ms"] = True
            self.assertEqual(send(server, example_trace("invalid", [invalid]))[0], 400)
            invalid = {**example_span("a"), "output": "x" * 12289}
            self.assertEqual(send(server, example_trace("long", [invalid]))[0], 400)
            self.assertEqual(send(server, example_trace("empty"))[0], 400)
            self.assertEqual(request(server, "GET", path="/health")[0], 200)

    def test_cycles_and_missing_spans_are_incomplete(self):
        store = TraceStore()
        store.ingest({"traces": [example_trace("cycle", [example_span("a", "b"), example_span("b", "a")], end=2)]})
        self.assertFalse(store.snapshot(AGENT, "cycle")["complete"])
        store.ingest({"traces": [example_trace("missing", [example_span("a")], end=2)]})
        self.assertFalse(store.snapshot(AGENT, "missing")["complete"])

    def test_export_worker_start_failure_is_isolated(self):
        from unittest.mock import patch

        with collector() as server, client_for(server) as client:
            @client.trace()
            def action():
                return 42

            with patch("project_b_agent_sdk.exporter.Thread.start", side_effect=RuntimeError):
                self.assertEqual(action(), 42)
            self.assertTrue(client.flush())
            self.assertEqual(client.stats.dropped, 2)
            self.assertEqual(server.replies, [])
