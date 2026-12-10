"""Exercise the HTTP workbench and a separate deterministic Agent via real sockets."""

from hashlib import sha256
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from examples.mock_agents.configure import shopping_config
from examples.mock_agents.migrate_shopping import shopping_suite
from examples.mock_agents.shopping_agent_server import create_mock
from examples.mock_agents.shopping_source.run_eval import ShoppingWorld, grade
from examples.seven_dimensions.server import create_server
from project_b.agent_http import AgentError, check_origin, connect
from project_b.agent_registry import base_url


class ExternalHTTPTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        self.mock = self.serve(create_mock())
        self.workbench = self.serve(create_server(port=0, project_b_data=self.data))
        self.base = f"http://127.0.0.1:{self.workbench.server_port}/api/v1"

    def serve(self, server):
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.stop, server, thread)
        return server

    @staticmethod
    def stop(server, thread):
        server.shutdown()
        thread.join(2)
        server.server_close()

    def request(self, path, payload=None, key=None, expected=200):
        headers = {"Content-Type": "application/json"}
        if payload is not None and key is not False:
            headers["Idempotency-Key"] = key or uuid4().hex
        data = json.dumps(payload).encode() if payload is not None else None
        try:
            response = urlopen(Request(self.base + path, data=data, headers=headers), timeout=5)
        except HTTPError as error:
            response = error
        with response:
            text = response.read().decode()
            self.assertEqual(response.status, expected, text[:500])
            return json.loads(text) if response.headers.get_content_type() == "application/json" else text

    def config(self, identity="echo", adapter="sync_http", scenario=None):
        config = shopping_config(self.mock.server_port, adapter)
        config.update(agent_id=identity, name=identity)
        config["timeout"] = {"request_timeout_ms": 1000, "execution_timeout_ms": 2000}
        if scenario:
            config["request"]["static_fields"] = {"scenario": scenario}
        if adapter == "async_http":
            config["async"]["poll_interval_ms"] = 15
        return config

    def register(self, config):
        self.request("/agents", config, expected=201)

    def suite(self, cases=None, identity="suite"):
        cases = cases or [{"case_id": "a", "title": "A", "input": {"message": "hi"}}]
        return self.request("/suites", {"suite_id": identity, "title": identity, "cases": cases}, expected=201)

    def run_payload(self, identity="echo", suite="suite", **overrides):
        return {"mode": "external_http", "suite_id": suite, "suite_version": "1",
                "agent_id": identity, "agent_config_version": "1", "judge_profile": "off", **overrides}

    def start_run(self, identity="echo", suite="suite", **overrides):
        return self.request("/runs", self.run_payload(identity, suite, **overrides), expected=202)["run_id"]

    def wait(self, run, expected="completed"):
        limit = monotonic() + 5
        while monotonic() < limit:
            status = self.request("/runs/" + run)
            if status["status"] in ("completed", "failed"):
                self.assertEqual(status["status"], expected, status)
                return status
            sleep(0.015)
        self.fail("run did not become terminal")

    def report(self, run):
        self.wait(run)
        return self.request(f"/runs/{run}/report")

    def test_config_versions_frozen_and_idempotent(self):
        config = self.config()
        self.assertEqual(self.request("/agents", config, key=False, expected=422)["error"]["code"], "INVALID_REQUEST")
        receipt = self.request("/agents", config, key="register", expected=201)
        self.assertEqual(receipt, self.request("/agents", config, key="register", expected=201))
        self.request("/agents", config, expected=409)
        config["name"] = "Changed"
        self.request("/agents", config, key="register", expected=409)
        self.request("/agents/echo/versions", config, expected=201)
        self.assertEqual(self.request("/agents/echo/versions/1")["name"], "echo")
        self.assertEqual(self.request("/agents/echo/versions/2")["name"], "Changed")
        self.assertEqual(self.request("/agents/echo")["latest_version"], "2")
        self.assertEqual(self.request("/agents")["total"], 1)
        self.request("/agents/echo/versions/9", expected=404)
        self.suite()
        run = self.start_run()
        self.assertEqual(self.report(run)["agent"]["name"], "echo")

    def test_bad_configs_and_incompatible_multiturn(self):
        for field, replacement in (
            ("base_url", "file://localhost"), ("base_url", "http://user:bad@localhost"),
            ("base_url", "http://localhost?x=1"),
            ("request", {"path": "//example.com/api"}),
            ("request", {"path": "/api/../chat"}),
            ("request", {"path": "/api/{input}"}),
            ("request", {"path": "/api/chat", "input_mapping": {"x": "case.expected"}}),
            ("request", {"path": "/api/chat", "input_mapping": {"x": "case.input.expected"}}),
            ("request", {"path": "/api/chat", "static_fields": {"extra": {"checks": []}}}),
            ("request", {"path": "/api/chat", "static_fields": {"password": "plaintext"}}),
            ("request", {"path": "/api/chat", "input_mapping": {"x": "case.input", "x.y": "turn.input"}}),
            ("timeout", {"request_timeout_ms": True}),
            ("auth", {"type": "bearer_env", "secret_ref": "PATH"}),
            ("auth", {"type": "api_key_env", "secret_ref": "PROJECT_B_AGENT_SECRET_TEST", "header": "Host"}),
            ("auth", {"type": "none", "value": "plaintext"}),
        ):
            with self.subTest(field=field, replacement=replacement):
                config = {**self.config(), "session_mode": "stateless", field: replacement}
                if field != "request":
                    config["request"].pop("session_field")
                self.request("/agents", config, expected=422)
        config = self.config()
        config["session_mode"] = "stateless"
        config["request"].pop("session_field")
        self.register(config)
        self.suite([{"case_id": "multi", "title": "Multi", "turns": [{"message": "one"}, {"message": "two"}]}])
        self.request("/runs", self.run_payload(), expected=422)
        self.request("/runs", self.run_payload("absent"), expected=404)
        self.request("/runs", self.run_payload(suite="absent"), expected=404)
        self.request("/runs", self.run_payload(records=[]), expected=422)
        self.assertEqual(self.mock.requests, [])

    def test_session_and_history_and_no_scoring_fields(self):
        turns = [{"message": "one", "extras": [{"checks": ["private"], "value": "safe"}]},
                 {"message": "two", "url": "http://example.invalid/ignored", "judge_results": ["private"]}]
        check = {"check_id": "text", "dimension": "result", "type": "exists", "source": "output.received",
                 "required": True}
        cases = [{"case_id": "first", "title": "A", "turns": turns, "input": {"global": ["context"]},
                  "expected": {"private": "ground-truth"}, "checks": [check], "rubric": "private",
                  "explainability": {"version": "1", "checks": {"text": {"name": "private-test-name", "purpose": "private-test-purpose"}}}},
                 {"case_id": "second", "title": "B", "input": {"message": "three"}}]
        self.suite(cases)
        config = self.config()
        config["request"]["input_mapping"]["envelope.values[1]"] = "turn.input.message"
        self.register(config)
        run = self.start_run(repeat_count=2)
        result = self.report(run)
        rows = result["cases"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({row["source_task_id"] for row in rows}), 4)
        payloads = [body for _, body in self.mock.requests]
        self.assertEqual(payloads[0]["conversation"], payloads[1]["conversation"])
        self.assertEqual(payloads[2]["conversation"], payloads[3]["conversation"])
        self.assertEqual(len({body["conversation"] for body in payloads}), 4)
        self.assertEqual(payloads[0]["query"]["extras"], [{"value": "safe"}])
        self.assertEqual(payloads[0]["envelope"]["values"], [None, "one"])
        self.assertEqual(payloads[1]["query"]["message"], "two")
        self.assertNotIn("ground-truth", json.dumps(payloads))
        self.assertNotIn("judge_results", json.dumps(payloads))
        self.assertNotIn("rubric", json.dumps(payloads))
        self.assertNotIn("explainability", json.dumps(payloads))
        self.assertNotIn("private-test-purpose", json.dumps(payloads))
        self.assertEqual(rows[0]["turns"][0]["input"], turns[0])
        self.assertEqual(rows[0]["input"], cases[0]["input"])
        self.assertEqual(self.request(f"/runs/{run}/cases/first?repeat_index=1")["repeat_index"], 1)

        config = self.config("history")
        config["session_mode"] = "history"
        config["request"].pop("session_field")
        config["request"]["history_field"] = "history"
        self.register(config)
        self.report(self.start_run("history"))
        first, second, single = (body for _, body in self.mock.requests[-3:])
        self.assertEqual(first["history"], [])
        self.assertEqual([item["role"] for item in second["history"]], ["user", "assistant"])
        self.assertEqual(second["history"][0]["content"]["message"], "one")
        self.assertEqual(single["history"], [])

        config = self.config("stateless")
        config["session_mode"] = "stateless"
        config["request"].pop("session_field")
        self.register(config)
        self.suite(identity="single")
        self.report(self.start_run("stateless", "single"))
        self.assertNotIn("history", self.mock.requests[-1][1])
        self.assertNotIn("conversation", self.mock.requests[-1][1])

    def test_http_failures_and_no_post_retry(self):
        self.suite()
        scenarios = {
            "rate_limit": "AGENT_RATE_LIMITED", "server_error": "AGENT_SERVER_ERROR",
            "bad_json": "RESPONSE_PARSE_ERROR", "missing": "OUTPUT_MAPPING_ERROR",
            "huge": "RESPONSE_TOO_LARGE", "redirect": "AGENT_REDIRECT_BLOCKED",
            "slow_post": "AGENT_TIMEOUT", "result_failure": "AGENT_RESULT_FAILED",
        }
        for scenario, code in scenarios.items():
            with self.subTest(scenario=scenario):
                config = self.config(scenario, scenario=scenario)
                if scenario == "slow_post":
                    config["timeout"]["request_timeout_ms"] = 100
                self.register(config)
                count = len(self.mock.requests)
                response = self.report(self.start_run(scenario))["cases"][0]
                self.assertEqual(response["execution"]["status"], "failed")
                self.assertEqual(response["error"]["code"], code)
                self.assertEqual(len(self.mock.requests), count + 1)
                if scenario == "slow_post":
                    self.assertIs(response["error"]["outcome_uncertain"], True)
        config = self.config("unreachable")
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            config["base_url"] = f"http://127.0.0.1:{unused.getsockname()[1]}"
        config["timeout"] = {"request_timeout_ms": 3500, "execution_timeout_ms": 4000}
        self.register(config)
        response = self.report(self.start_run("unreachable"))["cases"][0]
        self.assertEqual(response["error"]["code"], "AGENT_CONNECTION_ERROR")

    def test_failed_turn_stops_case_but_does_not_stop_run(self):
        def turn(name, scenario):
            return {"message": name, "scenario": scenario}

        self.suite([{"case_id": "a", "title": "A", "turns": [
            turn("first", "ok"), turn("second", "server_error"), turn("never", "ok")]},
                    {"case_id": "b", "title": "B", "input": turn("next", "ok")}])
        config = self.config()
        config["request"]["input_mapping"]["scenario"] = "turn.input.scenario"
        self.register(config)
        report = self.report(self.start_run())
        first, second = report["cases"]
        self.assertEqual([t["input"]["message"] for t in first["turns"]], ["first", "second"])
        self.assertEqual(first["turns"][0]["output"]["received"]["message"], "first")
        self.assertFalse(first["observation"]["input_output"])
        self.assertEqual(first["error"]["code"], "AGENT_SERVER_ERROR")
        self.assertEqual(second["execution"]["status"], "completed")
        self.assertEqual(report["summary"]["execution"]["failed"], 1)
        self.assertEqual(len(self.mock.requests), 3)

    def test_async_persistence_status_result_and_errors(self):
        self.suite()
        config = self.config(adapter="async_http")
        config["async"]["poll_interval_ms"] = 100
        config["async"]["result_path"] = None
        self.register(config)
        payload = self.run_payload()
        job = self.request("/runs", payload, key="async-run", expected=202)
        run = job["run_id"]
        limit = monotonic() + 3
        while monotonic() < limit:
            progress = self.request(f"/runs/{run}")
            if progress.get("current_external_task_id"):
                break
            sleep(0.01)
        else:
            self.fail("task ID not published while the external task was active")
        self.assertEqual(progress["status"], "running")
        self.assertEqual(self.request(f"/runs/{run}/records")["external_tasks"][0]["task_id"], "mock-1")
        self.assertEqual(job, self.request("/runs", payload, key="async-run", expected=202))
        second = self.request("/runs", payload, key="async-run-2", expected=202)["run_id"]
        self.assertNotEqual(second, run)
        self.request("/runs", {**payload, "repeat_count": 2}, key="async-run", expected=409)
        result = self.report(run)["cases"][0]
        self.assertEqual(result["turns"][0]["external_task_id"], "mock-1")
        self.assertEqual(result["execution"]["external_status"], "success")
        queued_result = self.report(second)["cases"][0]
        self.assertEqual(queued_result["turns"][0]["external_task_id"], "mock-2")
        self.assertEqual(queued_result["execution"]["external_status"], "success")
        self.assertEqual(len(self.mock.requests), 2)

        scenarios = {"async_failure": "AGENT_TASK_FAILED", "needs_input": "INTERACTION_REQUIRED",
                     "async_timeout": "AGENT_EXECUTION_TIMEOUT", "missing_id": "TASK_ID_MAPPING_ERROR",
                     "retry_get": None}
        for name, code in scenarios.items():
            with self.subTest(name=name):
                config = self.config(name, adapter="async_http", scenario=name)
                if name == "async_timeout":
                    config["timeout"]["execution_timeout_ms"] = 130
                self.register(config)
                current = self.report(self.start_run(name))["cases"][0]
                self.assertEqual((current["error"] or {}).get("code"), code)
                if name == "retry_get":
                    self.assertEqual(current["execution"]["status"], "completed")
                    self.assertEqual(self.mock.tasks[current["turns"][0]["external_task_id"]]["polls"], 3)
                if name == "async_failure":
                    self.assertEqual(current["execution"]["external_status"], "error")
                    self.assertEqual(current["error"]["details"]["code"], "mock_task_failure")

    def test_observation_and_pure_text(self):
        def check(check_id, source, kind, expected):
            return {"check_id": check_id, "dimension": "evidence", "type": kind,
                    "source": source, "required": True, "expected": expected}

        self.suite([{"case_id": "a", "title": "A", "input": {"message": "test"}, "checks": [
            check("trace", "trace", "length_equals", 0), check("business", "business_state.cart", "exists", True),
            check("output", "output", "equals", None),
        ]}])
        for mode in ("empty_trace", "invalid_trace", "text", "json_null", "no_trace"):
            with self.subTest(mode=mode):
                config = self.config(mode, scenario=mode)
                config["capabilities"] = ["trace", "business_state", "token_usage"]
                if mode == "text":
                    config["response"] = {"format": "text"}
                self.register(config)
                attempt = self.report(self.start_run(mode))["cases"][0]
                self.assertIs(attempt["observation"]["trace"], mode == "empty_trace")
                self.assertIs(attempt["observation"]["business_state"], False)
                self.assertEqual([row["status"] for row in attempt["checks"][:2]],
                                 ["pass" if mode == "empty_trace" else "unknown", "unknown"])
                if mode == "text":
                    self.assertEqual(attempt["output"], {"text": "模拟纯文本"})
                    self.assertIsNone(attempt["metrics"]["agent_elapsed_ms"])
                    self.assertIsNone(attempt["metrics"]["agent_tokens"])
                    self.assertIsNone(attempt["metrics"]["agent_cost"])
                if mode == "json_null":
                    self.assertTrue(attempt["observation"]["input_output"])
                    self.assertEqual(attempt["checks"][2]["status"], "pass")
                if mode == "invalid_trace":
                    self.assertIn("trace", attempt["evidence_issues"]["0"])

    def test_nonempty_evidence_and_http_timing(self):
        config = self.config(scenario="evidence")
        config["response"]["evidence"]["metrics_mapping"].update(
            agent_tokens="$.usage.tokens", agent_cost="$.usage.cost")
        self.register(config)
        self.suite([{"case_id": "a", "title": "A", "input": {"message": "test"},
                     "checks": ["artifact_readable", "elapsed_recorded"]}])
        report = self.report(self.start_run())
        attempt = report["cases"][0]
        self.assertEqual(attempt["artifacts"][0]["ref"], "mock://sample")
        self.assertEqual(attempt["business_state"], {"counter": 1})
        self.assertEqual(attempt["metrics"], {"agent_elapsed_ms": 7, "agent_tokens": 8, "agent_cost": 0.01})
        self.assertTrue(attempt["observation"]["cost"])
        self.assertTrue(attempt["observation"]["token_usage"])
        self.assertEqual([item["status"] for item in attempt["checks"]], ["pass", "pass"])
        self.assertEqual(report["summary"]["http_elapsed_ms"]["total"], attempt["execution"]["http_elapsed_ms"])
        self.assertEqual(report["summary"]["agent"]["agent_elapsed_ms"]["total"], 7)

    def test_header_auth_and_reflected_credential_redacted(self):
        self.suite()
        name = "PROJECT_B_AGENT_SECRET_TEST"
        secret = "fake-test-" + uuid4().hex
        with patch.dict("os.environ", {name: secret}):
            for kind in ("bearer_env", "api_key_env"):
                config = self.config(kind, scenario="echo_auth")
                config["auth"] = {"type": kind, "secret_ref": name}
                if kind == "api_key_env":
                    config["auth"]["header"] = "X-Test-Key"
                self.register(config)
                stored = self.request(f"/agents/{kind}/versions/1")
                self.assertEqual(stored["auth"]["secret_ref"], name)
                self.assertNotIn(secret, json.dumps(stored))
                run = self.start_run(kind)
                report = self.report(run)
                self.assertEqual(report["cases"][0]["output"]["auth"],
                                 "Bearer [REDACTED]" if kind == "bearer_env" else "[REDACTED]")
                self.assertNotIn("secret_ref", report["agent"]["auth"])
                self.assertNotIn(secret, self.request(f"/runs/{run}/report?format=html"))
                self.assertNotIn(secret, json.dumps(self.request(f"/runs/{run}/records")))
            self.assertNotIn(secret, (self.data / "agents.json").read_text(encoding="utf-8"))

    def test_shopping_conversion_end_to_end_and_restart(self):
        suite = shopping_suite()
        root = Path(__file__).resolve().parents[1] / "examples" / "mock_agents"
        original = json.loads((root / "shopping_source" / "cases.json").read_text(encoding="utf-8"))
        self.assertEqual(suite, json.loads((root / "shopping-suite.json").read_text(encoding="utf-8")))
        self.request("/suites", suite, expected=201)
        for adapter in ("sync_http", "async_http"):
            config = shopping_config(self.mock.server_port, adapter)
            self.register(config)
            run = self.start_run(config["agent_id"], suite["suite_id"])
            report = self.report(run)
            self.assertEqual(report["agent"]["adapter_type"], adapter)
            self.assertEqual(report["summary"]["cases"]["pass"], 6)
            self.assertEqual(report["summary"]["http_elapsed_ms"]["observed"], 6)
            self.assertEqual(report["summary"]["agent"]["agent_elapsed_ms"]["total"], 18)
            for case, row in zip(original, report["cases"]):
                self.assertEqual(case["id"], row["case_id"])
                self.assertEqual(case["input"], row["input"])
                expect = case["expected"]
                self.assertEqual(expect["cart_after"], row["business_state"]["cart"])
                world = ShoppingWorld(case["world"], case["input"]["user_id"])
                world.trace = [entry["data"] for entry in row["trace"]]
                world.data["cart"] = row["business_state"]["cart"]
                self.assertTrue(all(grade(case, row["output"], world).values()))
                self.assertIsNone(row["metrics"]["agent_tokens"])
                self.assertIsNone(row["metrics"]["agent_cost"])
                self.assertTrue(row["observation"]["trace"])
                self.assertTrue(row["observation"]["artifacts"])
            rescore = self.request(f"/runs/{run}/rescore", {}, expected=202)["run_id"]
            self.assertEqual(self.report(rescore)["summary"]["cases"]["pass"], 6)
        path = self.data / "runs" / run / "report.json"
        digest = sha256(path.read_bytes()).hexdigest()
        self.assertIn("mock-shopping-async", self.request(f"/runs/{run}/report?format=html"))
        self.workbench.project_b.close()
        restarted = self.serve(create_server(port=0, project_b_data=self.data))
        self.base = f"http://127.0.0.1:{restarted.server_port}/api/v1"
        self.assertEqual(self.request(f"/runs/{run}/report"), report)
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), digest)
        self.assertEqual(len(self.request(f"/runs/{run}/records")["external_tasks"]), 6)
        self.assertEqual(self.request("/runs?mode=external_http")["total"], 2)

    def test_target_policy_rejects_sensitive_and_unapproved_addresses(self):
        for url in ("http://169.254.169.254", "http://100.100.100.200", "http://metadata.google.internal",
                    "http://192.168.5.100", "http://[fe80::1]"):
            with self.subTest(url=url), self.assertRaises(AgentError):
                check_origin(base_url(url))
        with patch.dict("os.environ", {"PROJECT_B_AGENT_ALLOWED_ORIGINS": "http://192.168.5.100:8787"}):
            check_origin(base_url("http://192.168.5.100:8787"))
            with self.assertRaises(AgentError):
                check_origin(base_url("http://192.168.5.100:8788"))
        entries = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
        with patch("project_b.agent_http.resolve", return_value=entries), self.assertRaises(AgentError):
            connect(base_url("http://unapproved.example.com"), monotonic() + 1)
