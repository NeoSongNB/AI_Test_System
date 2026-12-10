"""Offline protocol smoke tests. The model is in-memory fake data, not a verified provider."""

from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from uuid import uuid4

from project_b_agent_sdk import Client, RUN_HEADER, TRACE_HEADER, TRIAL_HEADER
from sdk.python.examples.mock_collector import create_server as collector_server

from .faq_agent import (AGENT_ID, ChatCompletionsModel, ModelUnavailable, create_server, registration,
                        token_usage, validate_model_endpoint)


class FakeModel:
    model_name = "test-only-model"

    def __init__(self):
        self.calls = []

    def __call__(self, question, document):
        self.calls.append((question, document))
        if question == "provider failure":
            raise ModelUnavailable("test failure")
        return "test response", {"total_tokens": 5}


class ReferenceAgentTest(unittest.TestCase):
    def setUp(self):
        key = uuid4().hex
        self.collector = self.serve(collector_server(0, key))
        client = Client(f"http://127.0.0.1:{self.collector.server_port}", key,
                        agent_id=AGENT_ID, agent_version="1", capture_output=True,
                        capture_input=True, flush_interval=.01)
        self.addCleanup(client.close)
        self.model = FakeModel()
        self.server = self.serve(create_server(0, client, self.model))

    def serve(self, server):
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()

        def close():
            server.shutdown()
            worker.join(2)
            server.server_close()
        self.addCleanup(close)
        return server

    def call(self, message, headers=None, expected_status=200):
        request = Request(f"http://127.0.0.1:{self.server.server_port}/api/answer",
                          json.dumps({"message": message, "topic": "library"}).encode(),
                          {"Content-Type": "application/json", **(headers or {})})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.status, expected_status)
            return json.load(response)

    def test_evaluation_and_online_are_distinct(self):
        headers = {RUN_HEADER: "run-example", TRIAL_HEADER: "trial-example", TRACE_HEADER: "trace-example"}
        response = self.call("when?", headers)
        self.assertEqual(response["output"]["source_id"], "demo-library-1")
        self.assertEqual(response["usage"]["total_tokens"], 5)
        trace = self.collector.store.snapshot(AGENT_ID, "trace-example")
        self.assertTrue(trace["complete"])
        self.assertEqual(trace["run_id"], "run-example")
        self.assertEqual(trace["trial_id"], "trial-example")
        spans = {span["type"]: span for span in trace["spans"]}
        self.assertEqual(set(spans), {"agent", "skill", "tool", "llm"})
        self.assertEqual(trace["root_span_ids"], [spans["agent"]["span_id"]])
        self.assertEqual(spans["skill"]["parent_span_id"], spans["agent"]["span_id"])
        for kind in ("tool", "llm"):
            self.assertEqual(spans[kind]["parent_span_id"], spans["skill"]["span_id"])
        self.assertNotEqual((trace.get("metadata") or {}).get("traffic_source"), "online")

        self.call("when online?")
        keys = list(self.collector.store._traces)
        other = next(trace_id for agent, trace_id in keys if agent == AGENT_ID and trace_id != "trace-example")
        online = self.collector.store.snapshot(AGENT_ID, other)
        self.assertTrue(online["complete"])
        self.assertEqual(online["metadata"]["traffic_source"], "online")
        self.assertIsNone(online["run_id"])
        self.assertIsNone(online["trial_id"])
        self.assertEqual(len(self.model.calls), 2)

    def test_model_failure_is_not_faked(self):
        headers = {RUN_HEADER: "run-failure", TRIAL_HEADER: "trial-failure", TRACE_HEADER: "trace-failure"}
        response = self.call("provider failure", headers, expected_status=502)
        self.assertFalse(response["ok"])
        trace = self.collector.store.snapshot(AGENT_ID, "trace-failure")
        self.assertTrue(trace["complete"])
        self.assertEqual(trace["end"]["status"], "error")

    def test_reference_suite_matches_workbench_contract(self):
        try:
            from project_b.data import normalize_suite
        except ModuleNotFoundError as exc:
            if exc.name in {"sqlalchemy", "dotenv", "pydantic_settings", "pydantic"}:
                self.skipTest("Install workbench requirements to check suite")
            raise
        suite = normalize_suite(json.loads(Path(__file__).with_name("faq-suite.json").read_text(encoding="utf-8")))
        self.assertEqual(suite["cases"][0]["input"]["topic"], "library")

    def test_reference_config_matches_workbench_contract(self):
        try:
            from project_b.agent_registry import normalize_config
        except ModuleNotFoundError as exc:
            if exc.name in {"sqlalchemy", "dotenv", "pydantic_settings", "pydantic"}:
                self.skipTest("Install workbench requirements to check registration")
            raise
        config = registration(self.server.server_port)
        normalized = normalize_config(deepcopy(config), AGENT_ID, "1")
        self.assertEqual(normalized["request"]["path"], "/api/answer")

    def test_configured_model_http_boundary_uses_actual_response(self):
        requests = []

        class ModelHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                data = json.dumps({"choices": [{"message": {"content": "provider test answer"}}],
                                   "usage": {"prompt_tokens": 2, "completion_tokens": 1}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        provider = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler))
        model = ChatCompletionsModel(f"http://127.0.0.1:{provider.server_port}/v1/chat/completions",
                                     "operator-model")
        answer, usage = model("question", "retrieved document")
        self.assertEqual(answer, "provider test answer")
        self.assertEqual(usage["total_tokens"], 3)
        self.assertEqual(requests[0][0], "/v1/chat/completions")
        self.assertIn("retrieved document", requests[0][1]["messages"][1]["content"])
        self.assertEqual(requests[0][1]["model"], "operator-model")

    def test_provider_usage_and_validation(self):
        self.assertEqual(token_usage({"usage": {"prompt_tokens": 3, "completion_tokens": 2}}),
                         {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5})
        self.assertEqual(token_usage({"usage": {"total_tokens": -1}}), {})
        for bad in ("", "http://example.org/v1/chat/completions", "https://localhost/v1",
                    "https://user:pw@example.org/v1/chat/completions"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_model_endpoint(bad)
        self.assertEqual(validate_model_endpoint("http://127.0.0.1:8080/v1/chat/completions").port, 8080)


if __name__ == "__main__":
    unittest.main()
