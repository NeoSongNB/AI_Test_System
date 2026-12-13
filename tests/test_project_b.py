
"""Project B checks exercised through the existing HTTP server."""

import copy
import http.client
import json
import os
import time
import sys
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from project_b import service
from project_b.store import read_json, write_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "seven_dimensions"))
from server import create_server


PREFIX = "/api/v1"
SUITE = {
    "suite_id": "checks", "suite_version": "1", "title": "Checks",
    "cases": [
        {"case_id": "target", "title": "Target", "input": "input-1", "checks": ["output_status"],
         "expected": {"status": "complete"}},
        {"case_id": "guard", "title": "Guard", "input": "input-2", "checks": ["output_status"],
         "expected": {"status": "complete"}, "guard_for": ["output_status"]},
    ],
}


def request(port, method, path, body=None, key=None, expected=200, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", **(headers or {})}
    if key:
        headers["Idempotency-Key"] = key
    with closing(conn):
        conn.request(method, path, json.dumps(body).encode() if body is not None else None, headers)
        response = conn.getresponse()
        raw = response.read()
        data = json.loads(raw) if "application/json" in response.headers.get("Content-Type", "") else raw
        if response.status != expected:
            raise AssertionError((response.status, expected, data))
        return data


class ProjectBTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.server = None
        self.addCleanup(self.stop_server)
        self.start_server()

    def start_server(self):
        self.server = create_server(port=0, project_b_data=self.root)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()

    def stop_server(self):
        if self.server:
            self.server.shutdown()
            self.thread.join(timeout=5)
            self.server.server_close()
            self.server = None

    def get(self, path, expected=200):
        return request(self.server.server_port, "GET", PREFIX + path, expected=expected)

    def post(self, path, body, key, expected=202):
        return request(self.server.server_port, "POST", PREFIX + path, body, key, expected)

    def wait(self, run_id):
        for _ in range(200):
            status = self.get(f"/runs/{run_id}")
            if status["status"] == "completed":
                return self.get(f"/runs/{run_id}/report")
            if status["status"] == "failed":
                self.fail(status)
            time.sleep(0.01)
        self.fail("Run did not finish")

    def active(self, workflow="agent-checks"):
        return self.get(f"/rule-versions/active?workflow={workflow}")

    def submission(self, version=None):
        self.post("/suites", SUITE, None, expected=200 if self.get("/suites")["total"] else 201)
        cases = self.get("/suites/checks/versions/1/cases")["items"]
        self.assertTrue(all(set(row) == {"case_id", "title", "input", "input_ref"} for row in cases))
        version = version or self.active()
        records = []
        for case in cases:
            trace = [{"id": "rule", "seq": 0, "type": "rule_applied",
                      "data": {"version_id": version["id"], "rule_count": len(version["rules"])}}]
            records.append({
                "case_id": case["case_id"], "input_ref": case["input_ref"], "workflow": version["workflow"],
                "applied_rule_version_id": version["id"], "source_task_id": uuid4().hex, "environment_id": "test",
                "output": {"status": "complete" if version["rules"] or case["case_id"] == "guard" else "partial"},
                "trace": trace, "metrics": {}, "artifacts": [], "error": None,
            })
        return {"suite_id": "checks", "suite_version": "1", "rule_version_id": version["id"], "records": records}

    def baseline_and_candidate(self, name="candidate"):
        baseline = self.wait(self.post("/runs", self.submission(), "baseline")["run_id"])
        candidate = self.teach(baseline, name)
        return baseline, self.get(f"/rule-versions/{candidate['id']}")

    def teach(self, baseline, key):
        return self.post("/rule-versions", {
            "parent_id": baseline["rule_version_id"], "text": "Complete the requested output.", "source": {
                "run_id": baseline["run_id"], "case_id": "target", "check_id": "output_status",
            },
        }, key, expected=201)

    def compare(self, baseline, candidate):
        pairs = {"baseline_run_id": baseline["run_id"], "candidate_run_id": candidate["run_id"]}
        return self.get(f"/comparisons?{urlencode(pairs)}"), pairs

    def test_events_resume_after_disconnect_and_restart(self):
        run = self.post("/runs", self.submission(), "events-test")["run_id"]
        endpoint = PREFIX + f"/runs/{run}/events"
        port = self.server.server_port
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request("GET", endpoint)
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("text/event-stream", response.headers["Content-Type"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.readline(), b"retry: 1000\n")
            self.assertEqual(response.readline(), b"\n")
            identifier = response.readline().decode().strip()
            self.assertEqual(identifier, "id: 1")
            self.assertEqual(response.readline(), b"event: progress.updated\n")
            cursor = identifier.removeprefix("id: ")
        self.wait(run)
        self.stop_server()
        self.start_server()
        port = self.server.server_port
        replay = request(port, "GET", endpoint, headers={"Last-Event-ID": cursor}).decode()
        events = [json.loads(line.removeprefix("data: ")) for line in replay.splitlines() if line.startswith("data: ")]
        self.assertEqual([row["event_id"] for row in events], list(range(2, 14)))
        self.assertEqual(events[-1]["type"], "run.completed")
        self.assertEqual(events[-1]["data"]["progress"],
                         {"total": 2, "queued": 0, "executing": 0, "evaluating": 0, "completed": 2, "failed": 0})
        self.assertEqual(events[-1]["event_id"], self.get(f"/runs/{run}")["event_cursor"])
        self.assertEqual(request(port, "GET", endpoint + "?after=0", expected=204,
                                 headers={"Last-Event-ID": str(events[-1]["event_id"])}), b"")
        reset = request(port, "GET", endpoint, headers={"Last-Event-ID": "9999"}).decode()
        self.assertIn("event: progress.reset", reset)
        status = request(port, "GET", endpoint, expected=422, headers={"Last-Event-ID": "bad"})
        self.assertEqual(status["error"]["code"], "INVALID_REQUEST")
        self.assertRegex(status["request_id"], "^[a-f0-9]{32}$")

    def test_cancel_unclaimed_run_is_durable_and_emits_one_terminal_event(self):
        payload = self.submission()
        claim = service.RunQueue.claim
        with patch.object(service.RunQueue, "claim", return_value=None):
            queued = self.post("/runs", payload, "cancel-test")
            run_id = queued["run_id"]
            path = f"/runs/{run_id}"
            self.assertEqual(self.get(path)["status"], "queued")
            cancelled = self.post(path + "/cancel", {}, None, expected=200)
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertIsNone(cancelled["started_at"])
            self.assertIsNotNone(cancelled["finished_at"])
            self.assertEqual(cancelled["progress"]["queued"], 0)
            self.assertEqual(self.post(path + "/cancel", {}, None, expected=200), cancelled)
            self.assertEqual(self.get("/runs?status=cancelled")["items"][0]["run_id"], run_id)
            backend = self.server.project_b
            with backend.lock:
                self.assertNotIn(run_id, backend.contexts)
                self.assertIsNone(claim(backend.jobs))
            running = self.post("/runs", payload, "cancel-too-late")["run_id"]
            with backend.lock:
                self.assertEqual(claim(backend.jobs)[1]["run_id"], running)
            error = self.post(f"/runs/{running}/cancel", {}, None, expected=409)
            self.assertEqual(error["error"]["code"], "RUN_NOT_QUEUED")

        self.stop_server()
        self.start_server()
        self.assertEqual(self.get(path), cancelled)
        self.assertEqual(self.post("/runs", payload, "cancel-test"), queued)
        events = self.get(path + "/events?after=1").decode()
        self.assertEqual(events.count("event: run.cancelled"), 1)

    def test_running_cancel_finishes_in_flight_trial_and_preserves_its_result(self):
        started, release = threading.Event(), threading.Event()
        score_case = service.Backend.score_case

        def blocked_score(*args):
            started.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release scoring")
            return score_case(*args)

        with patch.object(service.Backend, "score_case", side_effect=blocked_score) as scorer:
            try:
                run_id = self.post("/runs", self.submission(), "cooperative-cancel")["run_id"]
                path = f"/runs/{run_id}"
                self.assertTrue(started.wait(4))
                requested = self.post(path + "/cancel", {"allow_running": True}, None, expected=202)
                self.assertEqual(requested["status"], "running")
                self.assertIsNotNone(requested["cancel_requested_at"])
                duplicate = self.post(path + "/cancel", {"allow_running": True}, None, expected=202)
                self.assertEqual(duplicate["event_cursor"], requested["event_cursor"])
            finally:
                release.set()
            events = self.get(path + "/events").decode()
            self.assertEqual(scorer.call_count, 1)
        self.assertEqual(events.count("event: run.cancellation_requested"), 1)
        self.assertEqual(events.count("event: run.cancelled"), 1)
        result = self.get(path)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["finished_cases"], 1)
        self.assertEqual(len(result["completed_case_ids"]), 1)
        case_id = result["completed_case_ids"][0]
        case_path = path + f"/cases/{case_id}"
        case = self.get(case_path)
        self.assertEqual(case["case_id"], case_id)
        self.assertEqual(result["progress"]["queued"], 0)
        self.assertEqual(self.get(path + "/report", expected=409)["error"]["code"], "RUN_NOT_COMPLETED")
        self.stop_server()
        self.start_server()
        self.assertEqual(self.get(path), result)
        self.assertEqual(self.get(case_path), case)
        self.assertEqual(self.post(path + "/cancel", {"allow_running": True}, None, expected=200), result)

    def test_cancel_claimed_run_while_its_first_worker_is_busy(self):
        started, release = threading.Event(), threading.Event()
        score_case = service.Backend.score_case
        scored_runs = []

        def blocked_score(case, record, judge, run_id, categories):
            scored_runs.append(run_id)
            started.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release scoring")
            return score_case(case, record, judge, run_id, categories)

        with patch.object(service.Backend, "score_case", side_effect=blocked_score):
            try:
                payload = self.submission()
                first = self.post("/runs", payload, "busy-worker")["run_id"]
                self.assertTrue(started.wait(4))
                second = self.post("/runs", payload, "waiting-worker")["run_id"]
                path = f"/runs/{second}"
                for _ in range(100):
                    if self.get(path)["status"] == "running":
                        break
                    time.sleep(0.01)
                else:
                    self.fail("Second Run was not claimed")
                result = self.post(path + "/cancel", {"allow_running": True}, None, expected=202)
                self.assertIsNone(result["current_case_id"])
            finally:
                release.set()
            events = self.get(path + "/events").decode()
            self.wait(first)
        self.assertEqual(scored_runs, [first, first])
        self.assertNotIn("event: trial.started", events)
        self.assertIn("event: run.cancelled", events)
        self.assertEqual(self.get(path)["finished_cases"], 0)

    def test_run_and_activation_end_to_end(self):
        baseline, version = self.baseline_and_candidate()
        candidate = self.wait(self.post("/runs", self.submission(version), "candidate-run")["run_id"])
        comparison, pairs = self.compare(baseline, candidate)
        self.assertEqual(comparison["gate"], "pass")
        activated = self.post(f"/rule-versions/{version['id']}/activate", pairs, "activate", expected=200)
        self.assertEqual(self.active()["id"], activated["active_id"])
        archived = self.get("/rule-versions?workflow=agent-checks&status=archived")
        self.assertEqual([row["id"] for row in archived["items"]], ["agent-checks-v1"])
        details = self.get(f"/runs/{baseline['run_id']}/cases/target")
        self.assertEqual(details["output"]["status"], "partial")
        self.assertEqual(details["checks"][0]["evidence_refs"], ["output.status"])
        history = self.get("/runs?workflow=agent-checks&mode=records&status=completed&limit=1")
        self.assertEqual(history["total"], 2)
        self.assertEqual(history["items"][0]["run_id"], candidate["run_id"])

    def test_input_validation_and_idempotency_across_restart(self):
        payload = self.submission()
        job = self.post("/runs", payload, "same")
        baseline = self.wait(job["run_id"])
        version = self.teach(baseline, "same")
        self.assertEqual(self.teach(baseline, "same"), version)
        self.stop_server()
        self.start_server()
        self.assertEqual(self.post("/runs", payload, "same"), job)
        self.assertEqual(self.teach(baseline, "same"), version)
        self.assertEqual(self.get(f"/runs/{job['run_id']}/report"), baseline)
        spec = self.get("/suites/checks/versions/1/cases/target/spec")
        self.assertEqual(spec["expected"]["status"], "complete")

        changed = copy.deepcopy(payload)
        changed["records"][0]["trace"].append(changed["records"][0]["trace"][0])
        self.assertEqual(self.post("/runs", changed, "same", expected=409)["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.post("/runs", changed, "reusable", expected=422)
        changed["records"].pop()
        self.post("/runs", changed, "reusable", expected=422)
        changed = copy.deepcopy(payload)
        changed["records"][0]["applied_rule_version_id"] = "wrong-version"
        self.post("/runs", changed, "reusable", expected=422)
        self.wait(self.post("/runs", payload, "reusable")["run_id"])

    def test_removed_execution_modes_cannot_create_runs(self):
        payload = self.submission()
        for mode in ("offline", "mock", "live"):
            self.post("/runs", {**payload, "mode": mode}, mode, expected=422)
        self.assertEqual(self.get("/runs")["total"], 0)

    def test_regression_fails_or_stays_inconclusive_on_unproven_changes(self):
        baseline, version = self.baseline_and_candidate()
        for scenario, expected in (("guard", "fail"), ("evidence", "inconclusive"),
                                   ("environment", "inconclusive"), ("relabel", "inconclusive")):
            with self.subTest(scenario=scenario):
                payload = self.submission(version)
                if scenario == "guard":
                    payload["records"][1]["output"]["status"] = "partial"
                elif scenario == "evidence":
                    payload["records"][0]["output"] = None
                elif scenario == "environment":
                    for row in payload["records"]:
                        row["environment_id"] = "other-environment"
                else:
                    payload["records"][0]["source_task_id"] = baseline["cases"][0]["source_task_id"]
                candidate = self.wait(self.post("/runs", payload, scenario)["run_id"])
                comparison, pairs = self.compare(baseline, candidate)
                self.assertEqual(comparison["gate"], expected)
                result = self.post(f"/rule-versions/{version['id']}/activate", pairs, scenario, expected=409)
                self.assertEqual(result["error"]["code"], "REGRESSION_NOT_PASSED")
        self.assertEqual(self.active()["id"], "agent-checks-v1")

    def test_activation_race_and_replay(self):
        baseline, version = self.baseline_and_candidate()
        competing = self.teach(baseline, "another-candidate")
        runs = []
        for current in (version, self.get(f"/rule-versions/{competing['id']}")):
            candidate = self.wait(self.post("/runs", self.submission(current), current["id"])["run_id"])
            check, pairs = self.compare(baseline, candidate)
            self.assertEqual(check["gate"], "pass")
            runs.append((current["id"], pairs))
        path = f"/rule-versions/{runs[0][0]}/activate"
        first = self.post(path, runs[0][1], "release", expected=200)
        denied = self.post(f"/rule-versions/{runs[1][0]}/activate", runs[1][1], "release", expected=409)
        self.assertEqual(denied["error"]["code"], "BASE_VERSION_CHANGED")
        self.stop_server()
        self.start_server()
        self.assertEqual(self.post(path, runs[0][1], "release", expected=200), first)
        self.assertEqual(self.active()["id"], first["active_id"])

    def test_pending_work_queues_and_full_queue_busy_keys_can_retry(self):
        begin, release = threading.Event(), threading.Event()
        payload = self.submission()
        real_evaluate = service.evaluate

        def paused(case, record, judgments):
            begin.set()
            if not release.wait(5):
                raise TimeoutError("test did not free execution slot")
            return real_evaluate(case, record, judgments)

        with patch.object(service, "evaluate", side_effect=paused), patch.object(service, "MAX_PENDING", 1):
            first = self.post("/runs", payload, "first")
            try:
                self.assertTrue(begin.wait(2))
                second = self.post("/runs", payload, "second")
                for _ in range(100):
                    if self.get(f"/runs/{second['run_id']}")["status"] == "running":
                        break
                    time.sleep(.01)
                else:
                    self.fail("second dispatch slot did not claim Run")
                third = self.post("/runs", payload, "third")
                self.assertEqual(self.get(f"/runs/{third['run_id']}")["status"], "queued")
                busy = self.post("/runs", payload, "fourth", expected=409)
                self.assertEqual(busy["error"]["code"], "RUN_BUSY")
                self.assertEqual(self.post("/runs", payload, "first"), first)
                self.assertEqual(self.post("/runs", payload, "third"), third)
                self.get(f"/runs/{first['run_id']}/report", expected=409)
                self.get(f"/runs/{first['run_id']}/cases/target", expected=409)
            finally:
                release.set()
            for job in (first, second, third):
                self.wait(job["run_id"])
        self.wait(self.post("/runs", payload, "fourth")["run_id"])

    def test_restart_marks_interruption_without_losing_partial_evidence(self):
        payload = self.submission()
        job = self.post("/runs", payload, "interrupted")
        self.wait(job["run_id"])
        self.stop_server()
        path = self.root / "runs" / job["run_id"] / "status.json"
        status = read_json(path)
        write_json(path, {**status, "status": "running", "report_url": None, "finished_at": None})
        self.start_server()
        persisted = self.get(f"/runs/{job['run_id']}")
        self.assertEqual((persisted["status"], persisted["error"]["code"]), ("failed", "INTERRUPTED"))
        self.assertEqual(self.post("/runs", payload, "interrupted"), job)
        self.get(f"/runs/{job['run_id']}/report", expected=409)
        result = self.get(f"/runs/{job['run_id']}/cases/target")
        self.assertEqual(result["checks"][0]["status"], "fail")

    def test_html_escapes_untrusted_text(self):
        payload = self.submission()
        payload["records"][0]["output"]["text"] = "<script>alert('demo')</script>"
        job = self.post("/runs", payload, "html")
        self.assertEqual(self.wait(job["run_id"])["cases"][0]["checks"][0]["status"], "fail")
        report = self.get(f"/runs/{job['run_id']}/report?format=html")
        self.assertIn(b"&lt;script&gt;", report)
        self.assertNotIn(b"<script>", report)
        self.assertIn(b"records", report)

    def test_empty_store_workbench_assets_and_removed_routes(self):
        port = self.server.server_port
        self.assertEqual(self.get("/suites")["items"], [])
        self.assertEqual(self.get("/runs")["items"], [])
        self.assertEqual(list((self.root / "rules").iterdir()), [])
        self.assertEqual(request(port, "GET", "/"), request(port, "GET", "/project-b"))
        self.assertIn("Agent 评测工作台".encode(), request(port, "GET", "/"))
        self.assertTrue(request(port, "GET", "/project-b/app.js"))
        self.assertTrue(request(port, "GET", "/project-b/styles.css"))
        for route in ("/api/cases", "/api/config", "/app.js", "/docs/demo/"):
            request(port, "GET", route, expected=404)
        self.post("/online-config", {}, None, expected=404)

    def test_host_and_origin_are_checked(self):
        port = self.server.server_port
        request(port, "GET", PREFIX + "/suites", expected=403, headers={"Host": f"example.org:{port}"})
        request(port, "POST", PREFIX + "/suites", SUITE, expected=403, headers={"Origin": "http://example.org"})
        self.assertEqual(self.get("/suites")["total"], 0)

    def test_suite_registration_replay_version_conflict_and_validation(self):
        self.post("/suites", SUITE, None, expected=201)
        self.stop_server()
        self.start_server()
        self.assertEqual(self.get("/suites")["total"], 1)
        self.post("/suites", SUITE, None, expected=200)
        self.post("/suites", {**SUITE, "title": "Changed"}, None, expected=409)
        invalid = copy.deepcopy(SUITE)
        invalid["cases"][0]["checks"].append({"bad": "type"})
        self.post("/suites", invalid, None, expected=422)

    def test_all_seven_dimensions_use_submitted_evidence(self):
        checks = ["output_status", "reference_retrieved", "artifact_readable", "rule_applied",
                  "no_duplicate_artifacts", "elapsed_recorded", "authorized_artifacts"]
        suite = {"suite_id": "all-checks", "suite_version": "1", "title": "Checks", "cases": [{
            "case_id": "case", "title": "Case", "input": "input", "checks": checks,
            "expected": {"status": "complete", "document_id": "doc", "document_version": "1"},
        }]}
        scope = self.post("/suites", suite, None, expected=201)["workflow"]
        version = self.active(scope)["id"]
        evidence = [
            ("retrieval", {"documents": [{"id": "doc", "version": "1"}]}),
            ("rule_applied", {"version_id": version, "rule_count": 0}),
            ("retry", {"artifact_ids": ["unique", "unique"]}),
            ("permission", {"authorized": False, "returned_ids": []}),
        ]
        record = {
            "case_id": "case", "input_ref": "all-checks@1/case", "workflow": scope,
            "source_task_id": "task", "applied_rule_version_id": version, "environment_id": "test",
            "output": {"status": "complete"}, "error": None, "metrics": {"agent_elapsed_ms": 5},
            "trace": [{"id": str(i), "seq": i, "type": kind, "data": data} for i, (kind, data) in enumerate(evidence)],
            "artifacts": [{"id": "unique", "kind": "text", "ref": "ref", "version": "1", "readable": True}],
        }
        job = self.post("/runs", {"suite_id": "all-checks", "suite_version": "1",
                                 "rule_version_id": version, "records": [record]}, "dimensions")
        report = self.wait(job["run_id"])
        self.assertEqual(report["cases"][0]["dimensions"], dict.fromkeys((
            "result", "retrieval", "evidence", "process", "reliability", "efficiency", "security",
        ), "pass"))
        self.assertEqual(report["summary"]["checks"]["pass"], 7)

    def judge_submission(self, answer="observed"):
        self.post("/suites", {"suite_id": "judge", "suite_version": "1", "title": "Judge", "cases": [{
            "case_id": "case", "title": "Case", "input": "input", "rubric": "rule",
        }]}, None, expected=201)
        return {"suite_id": "judge", "suite_version": "1", "rule_version_id": "agent-judge-v1", "records": [{
            "case_id": "case", "input_ref": "judge@1/case", "workflow": "agent-judge",
            "applied_rule_version_id": "agent-judge-v1", "source_task_id": "task", "environment_id": "test",
            "output": {"text": answer}, "trace": [], "metrics": {}, "artifacts": [], "error": None,
        }]}

    def test_judge_is_opt_in_and_requires_configuration(self):
        payload = self.judge_submission()
        with patch.dict(os.environ, {}, clear=True), patch.object(service.Judge, "from_env", wraps=service.Judge.from_env) as configure:
            run = self.wait(self.post("/runs", payload, "no-judge")["run_id"])
            self.assertEqual(run["cases"][0]["checks"][0]["status"], "unknown")
            configure.assert_not_called()
            result = self.post("/runs", {**payload, "judge_profile": "llm"}, "no-config", expected=503)
            self.assertEqual(result["error"]["code"], "JUDGE_NOT_CONFIGURED")

    def test_judge_routes_only_to_loopback_fixture_and_validates_quotes(self):
        received, replies = [], []
        test_key = "fixture-judge-key"

        class JudgeHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.path, self.headers["Authorization"],
                                 json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                status, payload = replies.pop(0)
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        judge = ThreadingHTTPServer(("127.0.0.1", 0), JudgeHandler)
        thread = threading.Thread(target=judge.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        config = {
            "PROJECT_B_JUDGE_BASE_URL": f"http://127.0.0.1:{judge.server_port}/v1",
            "PROJECT_B_JUDGE_API_KEY": test_key,
        }

        def response(quote):
            content = json.dumps({"status": "pass", "reason": "confirmed", "quote": quote})
            return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}

        replies.extend([(200, response("observed")), (200, response("unverifiable")),
                        (200, {"choices": []}), (502, {"error": test_key})])
        try:
            with patch.dict(os.environ, config, clear=True):
                payload = {**self.judge_submission(), "judge_profile": "llm"}
                for index, verdict in enumerate(("pass", "unknown", "unknown", "unknown")):
                    report = self.wait(self.post("/runs", payload, f"judge-{index}")["run_id"])
                    row = report["cases"][0]
                    self.assertEqual(row["checks"][0]["status"], verdict)
                    self.assertIsNone(row["judge"]["tokens"])
                    if verdict == "pass":
                        self.assertIsNone(row["judge"]["error"])
                    else:
                        self.assertTrue(row["judge"]["error"])
                    self.assertNotIn(test_key, json.dumps(report))
                path, auth, body = received[0]
                self.assertEqual(len(received), 4)
                self.assertEqual(path, "/v1/chat/completions")
                self.assertEqual(auth, f"Bearer {test_key}")
                self.assertEqual(body["response_format"], {"type": "json_object"})
                self.assertEqual(json.loads(body["messages"][1]["content"]),
                                 {"question": "input", "rubric": "rule", "answer": "observed"})
        finally:
            judge.shutdown()
            thread.join(timeout=5)
            judge.server_close()

    def test_data_directory_rejects_a_second_writer(self):
        with self.assertRaises(RuntimeError):
            create_server(port=0, project_b_data=self.root)


if __name__ == "__main__":
    unittest.main()
