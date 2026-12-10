"""Small, dependency-free checks for the independent evaluator center."""
import tempfile
import unittest
from pathlib import Path
from threading import RLock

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
        published = self.center.publish(draft["version_id"])
        adjusted, snapshot = apply_to_suite(self.backend, self.backend.suite, draft["version_id"])
        self.assertEqual(snapshot["snapshot_hash"], published["snapshot_hash"])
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


if __name__ == "__main__":
    unittest.main()
