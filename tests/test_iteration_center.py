"""Focused local tests for the guarded manual iteration workflow."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
import unittest

from project_b.checks import DIMENSIONS
from project_b.iteration_center import IterationCenter
from project_b.store import ApiError


def report(run_id, version, status, mode="external_http", source=None, revision="same"):
    return {
        "run_id": run_id, "status": "completed", "mode": mode, "execution_source": "external_http",
        "record_source_run_id": source or run_id, "agent": {"agent_id": "sample", "config_version": version},
        "suite_id": "suite", "suite_version": "1", "environment_id": "test", "evaluator_version": "1",
        "judge_profile": "off", "scoring_revision": revision, "rule_version_id": None,
        "repeat_count": 1, "case_versions": {"case": "1"},
        "cases": [{"case_id": "case", "repeat_index": 0, "case_status": status,
                   "dimensions": {dim: status if dim == "result" else "na" for dim in DIMENSIONS},
                   "checks": [{"check_id": "goal", "required": True, "dimension": "result",
                               "status": status, "reason": None, "evidence_refs": []}]}],
    }


class Backend:
    def __init__(self, root):
        self.runs = Path(root) / "runs"
        self.lock = RLock()
        self.reports = {"baseline": report("baseline", "1", "fail"), "candidate": report("candidate", "2", "pass"),
                        "rescore": report("rescore", "1", "pass", "rescore", "baseline", "new")}
        self.evidence = {key: [{"run_id": key, "case_id": "case", "repeat_index": 0, "output": "same"}]
                         for key in self.reports}

    def ensure_open(self):
        pass

    def report(self, run_id):
        return deepcopy(self.reports[run_id])

    def records(self, run_id):
        return {"records": deepcopy(self.evidence[run_id])}


class IterationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.backend = Backend(directory.name)
        self.center = IterationCenter(self.backend)

    def create(self, kind="agent"):
        source = {"case_id": "case", "check_id": "goal"} if kind == "agent" else {"note": "人工校准记录"}
        status, row = self.center.create({"kind": kind, "title": "Proposal", "change": "One change",
                                          "baseline_run_id": "baseline", "source": source}, "create")
        self.assertEqual(status, 201)
        return row["iteration_id"]

    def test_agent_comparison_and_review_persist(self):
        identity = self.create()
        _, compared = self.center.compare(identity, {"candidate_run_id": "candidate"}, "compare")
        self.assertEqual(compared["comparison"]["gate"], "pass")
        review = {"decision": "approve", "reviewer": "human", "reason": "verified target fix"}
        _, approved = self.center.review(identity, review, "review")
        self.assertEqual(approved["status"], "approved")
        self.assertFalse(approved["review"]["automatic_publish"])
        self.assertEqual(IterationCenter(self.backend).get(identity), approved)
        self.assertEqual(self.center.review(identity, review, "review"), (200, approved))
        with self.assertRaises(ApiError):
            self.center.compare(identity, {"candidate_run_id": "candidate"}, "closed")

    def test_agent_rejects_changed_scoring(self):
        identity = self.create()
        self.backend.reports["candidate"]["scoring_revision"] = "changed"
        _, compared = self.center.compare(identity, {"candidate_run_id": "candidate"}, "compare")
        self.assertFalse(compared["comparison"]["comparable"])
        self.assertEqual(compared["comparison"]["gate"], "inconclusive")
        with self.assertRaises(ApiError):
            self.center.review(identity, {"decision": "approve", "reviewer": "human", "reason": "wrong"}, "approve")

    def test_evaluator_requires_same_execution_evidence(self):
        identity = self.create("evaluator")
        _, compared = self.center.compare(identity, {"candidate_run_id": "rescore"}, "compare")
        comparison = compared["comparison"]
        self.assertTrue(comparison["same_execution_evidence"])
        self.assertEqual(comparison["gate"], "reviewable")
        # The unchanged Agent is not improved according to the raw comparison.
        self.assertFalse(comparison["run_comparison"]["comparable"])
        self.backend.evidence["rescore"][0]["output"] = "different"
        _, compared = self.center.compare(identity, {"candidate_run_id": "rescore"}, "recompare")
        self.assertEqual(compared["comparison"]["gate"], "inconclusive")
