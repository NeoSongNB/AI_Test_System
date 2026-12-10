"""Small, network-free unit coverage for report metrics and attribution state."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from project_b.attribution import AttributionCenter
from project_b.store import ApiError


class BackendStub:
    def __init__(self, base):
        self.runs = Path(base) / "runs"
        self.case_center = self
        self.calls = 0
        self.check = {"check_id": "bad", "dimension": "result", "status": "fail",
                      "reason": "wrong result", "evidence_refs": ["output.status"]}
        self.row = {"case_id": "a", "repeat_index": 0, "data_kind": "submitted", "checks": [self.check],
                    "dimensions": {"result": "fail"}, "output": {"status": "bad"}}

    def report(self, run_id):
        return {"cases": [self.row], "repeat_count": 1}

    def case_result(self, *args):
        return self.row

    def case_explanation(self, *args):
        return {"attempts": [{"checks": [{**self.check, "source": "output.status",
                                         "actual": {"state": "observed", "value": "bad"}}]}]}

    def add_candidate(self, payload):
        self.calls += 1
        return 201, {"id": "candidate"}

    def candidate_detail(self, identity):
        return {"id": identity}


class AttributionTest(unittest.TestCase):
    def test_review_then_feedback(self):
        with TemporaryDirectory() as folder:
            backend = BackendStub(folder)
            center = AttributionCenter(backend)
            source = {"run_id": "a" * 32, "case_id": "a", "repeat_index": 0, "check_id": "bad"}
            code, row = center.create(source)
            self.assertEqual(code, 201)
            self.assertEqual(center.create(source)[0], 200)
            identity = row["id"]
            self.assertEqual(center.run(source["run_id"])["failures"][0]["attribution_id"], identity)
            with self.assertRaises(ApiError):
                center.candidate(identity, {})
            with self.assertRaises(ApiError):
                center.review(identity, {"revision": 1, "status": "confirmed", "reason": "guess",
                                         "category": "model", "evidence_refs": ["fake"]})
            row = center.review(identity, {"revision": 1, "status": "confirmed", "reason": "Output shows bad.",
                                           "category": "tool", "evidence_refs": ["output.status"]})
            self.assertEqual(row["status"], "confirmed")
            self.assertEqual(center.candidate(identity, {})[0], 201)
            self.assertEqual(center.candidate(identity, {})[0], 200)
            self.assertEqual(backend.calls, 1)
            self.assertEqual(AttributionCenter(backend).detail(identity)["candidate_id"], "candidate")
            with self.assertRaises(ApiError):
                center.review(identity, {"revision": 3, "status": "insufficient", "reason": "changed"})

    def test_evidence_not_observed_cannot_confirm(self):
        with TemporaryDirectory() as folder:
            backend = BackendStub(folder)
            backend.row["observation"] = {"input_output": False}
            center = AttributionCenter(backend)
            _, row = center.create({"run_id": "a" * 32, "case_id": "a", "repeat_index": 0, "check_id": "bad"})
            self.assertIsNone(row["suggestion"])
            self.assertEqual(row["reviewable_refs"], [])
            with self.assertRaises(ApiError):
                center.review(row["id"], {"revision": 1, "status": "confirmed", "reason": "guess",
                                          "category": "tool", "evidence_refs": ["output.status"]})


if __name__ == "__main__":
    unittest.main()
