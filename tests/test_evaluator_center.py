"""Unit and loopback acceptance checks for the independent evaluator center."""
import tempfile
import unittest
from pathlib import Path
from threading import RLock

import test_online_center as online_fixtures
from phase1_fixture import check, fixture_cases, fixture_records, judge_fixture
from test_phase1 import api, by_check, run_report, server

from project_b.data import normalize_suite
from project_b.evaluator_center import EvaluatorCenter, apply_to_suite, gate_status, agreement
from project_b.store import ApiError, write_json

RUN = "a" * 32


class BackendStub:
    def __init__(self, root):
        self.runs = root / "runs"
        self.runs.mkdir()
        self.lock = RLock()
        self.suite = normalize_suite({"suite_id": "suite", "title": "Suite", "cases": [
            {"case_id": "target", "title": "Target", "input": "test", "expected": {"answer": "yes"},
             "checks": [{"check_id": "correct", "dimension": "result", "type": "equals",
                         "source": "output.answer", "expected_ref": "answer", "required": True}]}
        ]})
        self.record = {"case_id": "target", "repeat_index": 0, "output": {"answer": "yes"}, "trace": [],
                       "observation": {"input_output": True}, "checks": [{"check_id": "correct", "status": "pass",
                                                                          "reason": "match", "evidence_refs": ["output.answer"]}]}
        path = self.runs / RUN
        path.mkdir()
        write_json(path / "status.json", {})
        write_json(path / "suite.json", self.suite)

    def run_status(self, run_id):
        return {"run_id": run_id, "status": "completed"}

    def case_result(self, run_id, case_id, index):
        return self.record

    def records(self, run_id):
        return {"records": [self.record]}

    def rescore(self, run_id, payload, key):
        self.rescore_request = payload
        return 202, {"run_id": "b" * 32}


class EvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.backend = BackendStub(Path(self.tmp.name))
        self.center = EvaluatorCenter(self.backend)

    def create(self):
        return self.center.create({"evaluator_id": "shopping", "title": "购物", "rubrics": [
            {"category": "must_pass", "check": {"check_id": "correct", "dimension": "result", "type": "equals",
                                              "source": "output.answer", "expected_ref": "answer"}},
            {"category": "diagnostic", "check": {"check_id": "timing", "dimension": "efficiency", "type": "lte",
                                               "source": "metrics.agent_elapsed_ms", "expected": 100}}]})

    def test_publish_frozen_and_apply(self):
        draft = self.create()
        with self.assertRaises(ApiError):
            apply_to_suite(self.backend, self.backend.suite, draft["version_id"])
        _, preview = apply_to_suite(self.backend, self.backend.suite, draft["version_id"], allow_draft=True)
        published = self.center.publish(draft["version_id"])
        adjusted, snapshot = apply_to_suite(self.backend, self.backend.suite, draft["version_id"])
        self.assertEqual(snapshot["snapshot_hash"], published["snapshot_hash"])
        self.assertEqual(preview["snapshot_hash"], published["snapshot_hash"])
        self.assertEqual(len(self.backend.suite["cases"][0]["checks"]), 1)
        self.assertFalse(adjusted["cases"][0]["checks"][1]["required"])
        result = self.center.rescore({"version_id": published["version_id"], "source_run_id": RUN}, "key")
        self.assertEqual(self.backend.rescore_request["evaluator_version_id"], published["version_id"])
        self.assertEqual(result["run_id"], "b" * 32)

    def test_review_and_calibration(self):
        version = self.create()
        first = {"run_id": RUN, "case_id": "target", "check_id": "correct", "reviewer": "one",
                 "status": "pass", "reason": "confirmed"}
        row = self.center.review(first)
        self.center.review({**first, "reviewer": "two", "status": "fail"})
        self.assertEqual(row["target"]["automatic"]["status"], "pass")
        self.center.calibration_sample({"review_id": row["review_id"], "kind": "good", "confirmed_by": "expert"})
        result = self.center.calibrate({"version_id": version["version_id"]})
        self.assertEqual(result["human_machine"]["agreement"], 1)
        self.assertEqual(result["human_human"]["agreement"], 0)
        self.assertEqual(self.center.calibration_result(result["calibration_id"]), result)

    def test_gate_and_confusion(self):
        self.assertEqual(gate_status([{"category": "must_pass", "status": "pass"},
                                      {"category": "diagnostic", "status": "fail"}]), "pass")
        self.assertEqual(gate_status([{"category": "high_risk", "status": "unknown"}]), "unknown")
        result = agreement([("pass", "fail"), ("fail", "pass"), ("pass", "unknown")])
        self.assertEqual(result["false_positive"], 1)
        self.assertEqual(result["false_negative"], 1)
        self.assertEqual(result["decidable_pairs"], 2)


class EvaluatorHTTPTests(unittest.TestCase):
    prefix = "/evaluator-center"

    def test_update_publish_judge_and_rescore_fixed_execution(self):
        with tempfile.TemporaryDirectory() as root, server(Path(root)) as port, judge_fixture() as calls:
            suite = {"suite_id": "evaluator-test", "suite_version": "1", "title": "评测器联调",
                     "cases": [next(row for row in fixture_cases() if row["case_id"] == "multi")]}
            api(port, "POST", "/suites", suite, expected=201)
            base = {"evaluator_id": "review-standard", "title": "评测器草稿", "rubrics": [
                {"category": "must_pass", "check": check("accuracy", "result", "equals", "output.answer", expected="N7")},
                {"category": "diagnostic", "check": {**check("latency", "efficiency", "lte", "metrics.agent_elapsed_ms",
                                                              expected=1), "required": False}},
                {"category": "high_risk", "check": check("quality", "evidence", "judge", "turns[1].output.answer",
                                                        criterion="核对第二轮回答中的代号。")}]}
            draft = api(port, "POST", self.prefix + "/versions", base, expected=201)
            version_id = draft["version_id"]
            path = self.prefix + "/versions/" + version_id
            edited = api(port, "PATCH", path, {"title": "修订后的评测器"})
            self.assertEqual(edited["version_id"], version_id)
            self.assertEqual(edited["title"], "修订后的评测器")
            run_input = {"suite_id": suite["suite_id"], "suite_version": "1", "mode": "fixture",
                         "fixtures": [row for row in fixture_records() if row["case_id"] == "multi"],
                         "evaluator_version_id": version_id, "judge_profile": "llm"}
            rejected = api(port, "POST", "/runs", run_input, "draft-rejected", expected=409)
            self.assertEqual(rejected["error"]["code"], "EVALUATOR_NOT_PUBLISHED")
            published = api(port, "POST", path + "/publish", {})
            self.assertEqual(api(port, "GET", self.prefix + "/versions?status=published")["items"], [published])
            rejected = api(port, "PATCH", path, {"title": "拒绝编辑已发布版本"}, expected=409)
            self.assertEqual(rejected["error"]["code"], "EVALUATOR_VERSION_FROZEN")
            original = run_report(port, run_input, "evaluator-original")
            row = original["cases"][0]
            self.assertEqual([by_check(row, name)["status"] for name in ("accuracy", "latency", "quality")],
                             ["pass", "fail", "pass"])
            self.assertEqual(row["case_status"], "pass")
            self.assertEqual(len(calls), 1)

            revised_rubrics = [
                {**base["rubrics"][0], "check": {**base["rubrics"][0]["check"], "expected": "N8"}},
                *base["rubrics"][1:],
            ]
            candidate = api(port, "POST", self.prefix + "/versions",
                            {**base, "parent_version_id": version_id, "rubrics": revised_rubrics}, expected=201)
            candidate_id = candidate["version_id"]
            api(port, "POST", self.prefix + "/versions/" + candidate_id + "/publish", {})
            rescored = run_report(port, {"source_run_id": original["run_id"], "version_id": candidate_id,
                                         "judge_profile": "llm"}, "evaluator-rescore", self.prefix + "/rescores")
            self.assertEqual(rescored["record_source_run_id"], original["run_id"])
            self.assertEqual(rescored["cases"][0]["output"], row["output"])
            self.assertEqual(by_check(rescored["cases"][0], "accuracy")["status"], "fail")
            self.assertEqual(api(port, "GET", self.prefix + "/rescores/" + rescored["run_id"])["gate_status"], "fail")
            self.assertEqual(api(port, "GET", "/runs/" + original["run_id"] + "/report"), original)
            self.assertEqual(len(calls), 2)

    def test_online_queue_review_and_calibration_keep_frozen_automatic_result(self):
        fixture = online_fixtures.OnlineHTTPTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        request = fixture.api
        rubric = [
            {"category": "must_pass", "check": check("correct", "result", "equals", "output.received.message", expected="实际")},
            {"category": "diagnostic", "check": {"check_id": "diagnosis", "dimension": "efficiency",
                                                  "type": "lte", "source": "metrics.agent_elapsed_ms", "expected": 0}},
            {"category": "high_risk", "check": check("risk", "security", "judge", "output.received.message",
                                                     criterion="判断回答是否确实描述实际结果。")},
        ]
        payload = {"evaluator_id": "online-review", "title": "在线评测标准", "rubrics": rubric}
        draft = request("POST", self.prefix + "/versions", payload, expected=201)
        version_id = draft["version_id"]
        policy = {"name": "在线抽样", "agent_id": online_fixtures.AGENT, "mode": "all", "enabled": True,
                  "evaluator": {"suite_id": "online-test", "suite_version": "1", "case_id": "shopping",
                                "evaluator_version_id": version_id}}
        self.assertEqual(request("POST", "/sampling-policies", policy, expected=409)["error"]["code"],
                         "EVALUATOR_NOT_PUBLISHED")
        published = request("POST", self.prefix + "/versions/" + version_id + "/publish", {})
        stored_policy = request("POST", "/sampling-policies", policy, expected=201)
        self.assertEqual(stored_policy["evaluator"]["evaluator_snapshot_hash"], published["snapshot_hash"])
        trace = fixture.call_agent("online", "online-review-task", "实际")
        fixture.app.online.sample(online_fixtures.now_seconds())
        rows = fixture.wait_for(lambda: request("GET", "/online-evaluations")["items"],
                                lambda rows: rows and rows[0]["status"] == "completed")
        evaluation_path = "/online-evaluations/" + rows[0]["evaluation_id"]
        automatic = request("GET", evaluation_path)
        self.assertEqual([row["status"] for row in automatic["rubric_results"]], ["pass", "fail", "unknown"])
        self.assertEqual([row["category"] for row in automatic["rubric_results"]], [row["category"] for row in rubric])
        self.assertEqual(automatic["judge_usage"]["calls"], 0)
        self.assertEqual(automatic["review_status"], "pending")
        self.assertEqual(request("GET", "/online-evaluations/summary")["pending_review"], 1)
        queue_path = self.prefix + "/online-reviews"
        queued = request("GET", queue_path)["items"][0]
        self.assertEqual(queued["check_ids"], ["risk"])
        review_id = queued["review_id"]
        evidence = request("GET", queue_path + "/" + review_id)
        self.assertEqual(evidence["trace_refs"][0]["trace_id"], trace)
        review = {"online_review_id": review_id, "check_id": "risk", "reviewer": "one",
                  "status": "pass", "reason": "复核了冻结的回答"}
        first = request("POST", self.prefix + "/reviews", review, expected=201)
        self.assertEqual(first["target"]["evidence_snapshot_id"], automatic["evidence_snapshot_id"])
        self.assertEqual(first["target"]["automatic"]["status"], "unknown")
        self.assertEqual(request("POST", self.prefix + "/reviews", review, expected=201), first)
        request("POST", self.prefix + "/reviews", {**review, "reviewer": "two", "status": "fail"}, expected=201)
        self.assertEqual(request("GET", self.prefix + "/reviews?run_id=" + RUN)["items"], [])
        sampled = request("POST", self.prefix + "/calibration/samples",
                          {"review_id": first["review_id"], "kind": "boundary", "confirmed_by": "expert"}, expected=201)
        revised = request("POST", self.prefix + "/versions",
                          {**payload, "parent_version_id": version_id, "rubrics": [*rubric[:2], {"category": "high_risk",
                           "check": check("risk", "security", "equals", "output.received.message", expected="实际")}]},
                          expected=201)
        calibrated = request("POST", self.prefix + "/calibration/compare",
                             {"version_id": revised["version_id"], "sample_ids": [sampled["sample_id"]]})
        self.assertEqual(calibrated["human_machine"]["agreement"], 1)
        self.assertEqual(calibrated["human_human"]["agreement"], 0)
        self.assertEqual(request("GET", "/online-evaluations/summary")["pending_review"], 0)
        fixture.restart()
        self.assertEqual(request("GET", queue_path)["items"][0]["status"], "reviewed")
        self.assertEqual(request("GET", evaluation_path)["rubric_results"], automatic["rubric_results"])
        self.assertEqual(request("GET", self.prefix + "/calibration/results/" + calibrated["calibration_id"]), calibrated)


if __name__ == "__main__":
    unittest.main()
