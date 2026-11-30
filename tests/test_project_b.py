
"""Project B checks exercised through the existing HTTP server."""

import copy
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

from project_b import service
from project_b.demo import PREFIX, request, run_demo, target_status, wait_for_report
from project_b.mock_article import TEACHING_RULE, make_submission
from project_b.store import read_json, write_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "seven_dimensions"))
from server import RunManager, create_server


class ProjectBTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.server = None
        self.addCleanup(self.stop_server)
        self.start_server()

    def start_server(self):
        self.server = create_server(port=0, manager=RunManager(self.root / "legacy"), project_b_data=self.root)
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
        return wait_for_report(self.server.server_port, run_id)

    def active(self, workflow="article"):
        return self.get(f"/rule-versions/active?workflow={workflow}")

    def submission(self, version=None):
        cases = self.get("/suites/article-smoke/versions/1/cases")["items"]
        self.assertTrue(all(set(row) == {"case_id", "title", "input", "input_ref"} for row in cases))
        return make_submission("article-smoke", "1", cases, version or self.active())

    def baseline_and_candidate(self, name="candidate"):
        baseline = self.wait(self.post("/runs", self.submission(), "baseline")["run_id"])
        candidate = self.teach(baseline, name)
        return baseline, self.get(f"/rule-versions/{candidate['id']}")

    def teach(self, baseline, key):
        return self.post("/rule-versions", {
            "parent_id": baseline["rule_version_id"], "text": TEACHING_RULE, "source": {
                "run_id": baseline["run_id"], "case_id": "product_claim", "check_id": "battery_matches_evidence",
            },
        }, key, expected=201)

    def compare(self, baseline, candidate):
        pairs = {"baseline_run_id": baseline["run_id"], "candidate_run_id": candidate["run_id"]}
        return self.get(f"/comparisons?{urlencode(pairs)}"), pairs

    def test_mock_end_to_end(self):
        result = run_demo(self.server.server_port, self.root)
        self.assertEqual((result["baseline"], result["candidate"], result["following"]), ("fail", "pass", "pass"))
        self.assertEqual(self.active()["id"], result["active_rule_version_id"])
        self.assertEqual(self.active("video")["id"], "video-v1")
        archived = self.get("/rule-versions?workflow=article&status=archived")
        self.assertEqual([row["id"] for row in archived["items"]], ["article-v1"])
        details = self.get(f"/runs/{result['baseline_run_id']}/cases/product_claim")
        self.assertEqual(details["output"]["facts"]["battery_hours"], 12)
        self.assertEqual(details["checks"][0]["evidence_refs"], ["output.facts.battery_hours", "trace:t2"])
        history = self.get("/runs?workflow=article&mode=mock&status=completed&limit=1")
        self.assertEqual(history["total"], 3)
        self.assertEqual(history["items"][0]["run_id"], result["following_run_id"])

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
        spec = self.get("/suites/article-smoke/versions/1/cases/product_claim/spec")
        self.assertEqual(spec["expected"]["document_version"], "2")

        changed = copy.deepcopy(payload)
        changed["records"][0]["trace"].append(changed["records"][0]["trace"][0])
        self.assertEqual(self.post("/runs", changed, "same", expected=409)["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.post("/runs", changed, "reusable", expected=422)
        changed["records"].pop()
        self.post("/runs", changed, "reusable", expected=422)
        changed = copy.deepcopy(payload)
        changed["records"][0]["applied_rule_version_id"] = "article-wrong"
        self.post("/runs", changed, "reusable", expected=422)
        self.wait(self.post("/runs", payload, "reusable")["run_id"])

    def test_video_offline_evidence_and_comparison_guard(self):
        payload = {"suite_id": "video-smoke", "suite_version": "1", "mode": "offline",
                   "rule_version_id": "video-v1", "fixture_id": "demo"}
        report = self.wait(self.post("/runs", payload, "offline")["run_id"])
        self.assertEqual([row["dimensions"]["result"] for row in report["cases"]], ["pass", "fail", "unknown"])
        self.assertEqual(report["cases"][0]["dimensions"]["security"], "na")
        comparison, _ = self.compare(report, report)
        self.assertEqual(comparison["gate"], "inconclusive")
        self.assertTrue(any("固定样本" in reason for reason in comparison["reasons"]))

    def test_regression_fails_or_stays_inconclusive_on_unproven_changes(self):
        baseline, version = self.baseline_and_candidate()
        for scenario, expected in (("guard", "fail"), ("evidence", "inconclusive"),
                                   ("environment", "inconclusive"), ("relabel", "inconclusive")):
            with self.subTest(scenario=scenario):
                payload = self.submission(version)
                if scenario == "guard":
                    payload["records"][1]["output"]["facts"]["battery_hours"] = 17
                elif scenario == "evidence":
                    payload["records"][0]["output"]["facts"] = {}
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
        self.assertEqual(self.active()["id"], "article-v1")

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

    def test_pending_work_shares_legacy_slot_and_busy_keys_can_retry(self):
        begin, release = threading.Event(), threading.Event()
        payload = self.submission()
        real_evaluate = service.evaluate

        def paused(case, record, mode):
            begin.set()
            if not release.wait(5):
                raise TimeoutError("test did not free execution slot")
            return real_evaluate(case, record, mode)

        with patch.object(service, "evaluate", side_effect=paused):
            first = self.post("/runs", payload, "first")
            try:
                self.assertTrue(begin.wait(2))
                busy = self.post("/runs", payload, "second", expected=409)
                self.assertEqual(busy["error"]["code"], "RUN_BUSY")
                self.assertEqual(self.post("/runs", payload, "first"), first)
                self.get(f"/runs/{first['run_id']}/report", expected=409)
                self.get(f"/runs/{first['run_id']}/cases/product_claim", expected=409)
                request(self.server.server_port, "POST", "/api/runs",
                        {"case_id": "normal", "mode": "offline"}, expected=409)
            finally:
                release.set()
            self.wait(first["run_id"])
        self.wait(self.post("/runs", payload, "second")["run_id"])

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
        result = self.get(f"/runs/{job['run_id']}/cases/product_claim")
        self.assertEqual(result["checks"][0]["status"], "fail")

    def test_html_escapes_untrusted_text_and_keeps_mock_label(self):
        payload = self.submission()
        payload["records"][0]["output"]["text"] = "<script>alert('demo')</script>"
        job = self.post("/runs", payload, "html")
        self.assertEqual(target_status(self.wait(job["run_id"])), "fail")
        report = self.get(f"/runs/{job['run_id']}/report?format=html")
        self.assertIn(b"&lt;script&gt;", report)
        self.assertNotIn(b"<script>", report)
        self.assertIn(b"mock", report)

    def test_workbench_assets_and_mock_submission(self):
        port = self.server.server_port
        self.assertIn('/project-b'.encode(), request(port, "GET", "/"))
        self.assertIn("自进化评测工作台".encode(), request(port, "GET", "/project-b"))
        self.assertTrue(request(port, "GET", "/project-b/app.js"))
        self.assertTrue(request(port, "GET", "/project-b/styles.css"))
        payload = {"suite_id": "article-smoke", "suite_version": "1", "rule_version_id": self.active()["id"]}
        first = self.post("/mock/article-records", payload, None, expected=200)
        second = self.post("/mock/article-records", payload, None, expected=200)
        self.assertEqual(self.get("/runs")["total"], 0)
        self.assertEqual(first["mode"], "mock")
        self.assertEqual(len(first["records"]), 3)
        self.assertTrue({row["source_task_id"] for row in first["records"]}.isdisjoint(
            row["source_task_id"] for row in second["records"]))
        self.post("/mock/article-records", {**payload, "suite_id": "video-smoke"}, None, expected=422)
        run = self.wait(self.post("/runs", first, "from-workbench")["run_id"])
        self.assertEqual(target_status(run), "fail")

    def test_data_directory_rejects_a_second_writer(self):
        with self.assertRaises(RuntimeError):
            create_server(port=0, project_b_data=self.root)


if __name__ == "__main__":
    unittest.main()
