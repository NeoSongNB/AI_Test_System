"""Stage 2 feedback through the real workbench API and a localhost SDK demo."""

import json
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

from examples.mock_agents.trace_agent_server import create_demo, demo_config, demo_suite
from examples.seven_dimensions.server import create_server
from project_b.online_metrics import now_seconds
from sdk.python.src.project_b_agent_sdk import Client

from test_online_center import serve
from test_phase1 import api


AGENT = "feedback-sdk-demo"
EVALUATOR = "/evaluator-center"


class Stage2FeedbackTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        data = Path(stack.enter_context(TemporaryDirectory()))
        key = uuid4().hex
        stack.enter_context(patch.dict("os.environ", {"PROJECT_B_TRACE_KEY_REFS":
            json.dumps({AGENT: "PROJECT_B_TEST_FEEDBACK_KEY"}), "PROJECT_B_TEST_FEEDBACK_KEY": key}))
        self.server = stack.enter_context(serve(create_server(port=0, project_b_data=data)))
        self.port = self.server.server_port
        self.collector = f"http://127.0.0.1:{self.port}"
        self.collector_key = key
        self.identities = {"sync": (AGENT, key)}
        self.demo = stack.enter_context(serve(create_demo(self.collector, self.identities)))
        self.stack = stack
        self.call("/agents", demo_config(self.demo.server_port, "sync", AGENT), expected=201)
        suite = demo_suite()
        suite["cases"][0]["checks"][1]["expected"] = "resolved"
        self.call("/case-center/suites", suite, expected=201)
        self.call("/case-center/suites/trace-demo/versions/1/publish", {})
        self.run = {"mode": "external_http", "agent_id": AGENT, "agent_config_version": "1",
                    "suite_id": suite["suite_id"], "suite_version": "1", "repeat_count": 2,
                    "environment_id": "feedback-sandbox", "judge_profile": "off"}

    def call(self, path, payload=None, *, expected=200, key=None):
        return api(self.port, "GET" if payload is None else "POST", path, payload,
                   key or (uuid4().hex if payload is not None else None), expected)

    def wait_for(self, probe, condition):
        deadline = monotonic() + 12
        while monotonic() < deadline:
            result = probe()
            if condition(result):
                return result
            sleep(.03)
        self.fail("Expected workbench state was not reached")

    def report(self, job):
        path = "/runs/" + job["run_id"]
        status = self.wait_for(lambda: self.call(path), lambda row: row["status"] in ("failed", "completed"))
        self.assertEqual(status["status"], "completed", status)
        return self.call(path + "/report")

    def confirm(self, source, reason, category="tool"):
        attribution = self.call("/attributions", source, expected=201)
        path = "/attributions/" + attribution["id"]
        self.assertTrue(attribution["reviewable_refs"], attribution)
        confirmed = self.call(path + "/review", {"revision": attribution["revision"], "status": "confirmed",
                              "category": category, "reason": reason, "evidence_refs": attribution["reviewable_refs"]})
        return path, confirmed

    def test_reports_online_attribution_candidate_and_agent_regression(self):
        baseline = self.report(self.call("/runs", self.run, expected=202))
        run_id = baseline["run_id"]
        self.assertEqual(baseline["summary"]["task_metrics"]["observed_attempts"], 2)
        repeated = baseline["summary"]["task_metrics"]["repeated_success"][1]
        self.assertEqual(repeated["pass_at_k"]["pass_rate"], 0)
        self.assertEqual(repeated["pass_power_k"]["pass_rate"], 0)
        path, process = self.confirm({"run_id": run_id, "case_id": "shopping", "repeat_index": 0,
                                      "check_id": "evidence-sdk"}, "检查标准与记录的 SDK 节点不一致。")
        ref = process["evidence"][0]["span_ref"]
        span = self.call(f"/traces/{ref['agent_id']}/{ref['trace_id']}/spans/{ref['span_id']}"
                         f"?snapshot_id={ref['snapshot_id']}")
        self.assertEqual(span["span_id"], ref["span_id"])
        offline_case = self.call(path + "/case-candidate", {}, expected=201)
        self.assertEqual(offline_case["evidence"]["trace_snapshot_id"], ref["snapshot_id"])

        self.call("/sampling-policies", {"name": "本机 SDK 采样", "agent_id": AGENT, "mode": "condition",
                  "enabled": True, "evaluator": {"suite_id": "trace-demo", "suite_version": "1", "case_id": "shopping"}},
                  expected=201)
        client = Client(endpoint=self.collector, api_key=self.collector_key, agent_id=AGENT, agent_version="1",
                        capture_input=True, capture_output=True, flush_interval=.02)
        self.addCleanup(client.close)
        agent = self.demo.instrument(client)
        with client.trace_context(metadata={"traffic_source": "online", "task_id": "feedback-case",
                                            "task_type": "购物", "task_phase": "final"}):
            agent("检查商品")
        self.assertTrue(client.flush(2))
        self.server.online.sample(now_seconds())
        online = self.wait_for(lambda: self.call("/online-evaluations")["items"],
                               lambda items: items and items[0]["status"] == "completed")[0]
        online_id = online["evaluation_id"]
        failures = self.call("/attributions/online-evaluations/" + online_id)["failures"]
        self.assertIn("outcome", [check["check_id"] for check in failures])
        online_path, attributed = self.confirm({"evaluation_id": online_id, "check_id": "outcome"},
                                               "线上 SDK 输出状态未达到固定标准。")
        self.assertTrue(attributed["trace_refs"])
        candidate = self.call(online_path + "/case-candidate", {}, expected=201)
        self.assertEqual(candidate["source"]["kind"], "online")
        self.assertEqual(candidate["case"]["case_type"], "bad")
        self.assertEqual(self.call(online_path + "/case-candidate", {})["id"], candidate["id"])
        self.assertEqual(self.call("/online-evaluations/" + online_id)["candidate_id"], candidate["id"])

        invalid = self.call("/iterations", {"kind": "agent", "title": "修复购物状态",
                            "change": "试图关联不同的失败 Rubric。",
                            "baseline_run_id": run_id,
                            "source": {"case_id": "shopping", "check_id": "evidence-sdk",
                                       "online_attribution_id": attributed["id"]}}, expected=422)
        self.assertEqual(invalid["error"]["code"], "INVALID_REQUEST")
        improved = self.stack.enter_context(serve(create_demo(self.collector, self.identities)))
        handler = improved.handlers["sync"]
        improved.handlers["sync"] = lambda message: {**handler(message), "status": "resolved"}
        self.call(f"/agents/{AGENT}/versions", demo_config(improved.server_port, "sync", AGENT), expected=201)
        proposal = self.call("/iterations", {"kind": "agent", "title": "修复购物状态",
                             "change": "本机模拟候选版本返回修复后的业务状态。",
                             "baseline_run_id": run_id, "planned_version": "2",
                             "source": {"case_id": "shopping", "check_id": "outcome",
                                        "online_attribution_id": attributed["id"]}}, expected=201)
        improved_run = self.report(self.call("/runs", {**self.run, "agent_config_version": "2"}, expected=202))
        repeated = improved_run["summary"]["task_metrics"]["repeated_success"][1]
        self.assertEqual(repeated["pass_at_k"]["pass_rate"], 1)
        self.assertEqual(repeated["pass_power_k"]["pass_rate"], 1)
        iteration = "/iterations/" + proposal["iteration_id"]
        legacy_request = {key: val for key, val in self.run.items() if key != "environment_id"}
        legacy = self.report(self.call("/runs", {**legacy_request, "agent_config_version": "2"}, expected=202))
        self.assertEqual(legacy["environment_id"], AGENT + "-v2")
        mismatched = self.call(iteration + "/compare", {"candidate_run_id": legacy["run_id"]})
        self.assertEqual(mismatched["comparison"]["gate"], "inconclusive")
        self.assertIn("environment_id 不一致。", mismatched["comparison"]["reasons"])
        self.assertEqual(improved_run["cases"][0]["environment_id"], "feedback-sandbox")
        compared = self.call(iteration + "/compare", {"candidate_run_id": improved_run["run_id"]})
        self.assertEqual(compared["comparison"]["gate"], "pass", compared["comparison"])
        review = self.call(iteration + "/review", {"decision": "approve", "reviewer": "工程验收",
                                                 "reason": "独立执行修复了原实际状态判定。"})
        self.assertEqual(review["status"], "approved")

    def test_evaluator_draft_uses_same_execution_and_releases_after_review(self):
        criterion = {"check_id": "outcome", "dimension": "result", "type": "equals", "source": "output.status"}

        def evaluator(expected, **fields):
            return {"evaluator_id": "feedback-test", "title": "购物状态校准", **fields, "rubrics": [
                {"category": "must_pass", "check": {**criterion, "expected": expected}}]}

        baseline_version = self.call(EVALUATOR + "/versions", evaluator("resolved"), expected=201)["version_id"]
        self.call(EVALUATOR + "/versions/" + baseline_version + "/publish", {})
        baseline = self.report(self.call("/runs", {**self.run, "evaluator_version_id": baseline_version}, expected=202))
        run_id = baseline["run_id"]
        review = self.call(EVALUATOR + "/reviews", {"run_id": run_id, "case_id": "shopping", "repeat_index": 0,
                           "check_id": "outcome", "reviewer": "标准审核", "status": "pass",
                           "reason": "记录中 observed 已符合这个 Case 的业务确认。"}, expected=201)
        self.assertEqual(review["target"]["automatic"]["status"], "fail")
        sample = self.call(EVALUATOR + "/calibration/samples", {"review_id": review["review_id"],
                           "kind": "boundary", "confirmed_by": "标准审核"}, expected=201)
        calibration_path = EVALUATOR + "/calibration/compare"
        before = self.call(calibration_path, {"version_id": baseline_version, "sample_ids": [sample["sample_id"]]})
        draft = self.call(EVALUATOR + "/versions", evaluator("observed", parent_version_id=baseline_version),
                          expected=201)
        version_id = draft["version_id"]
        version_path = EVALUATOR + "/versions/" + version_id
        self.call("/runs/" + run_id + "/rescore", {"evaluator_version_id": version_id}, expected=409)
        proposal = self.call("/iterations", {"kind": "evaluator", "title": "修订状态标准",
                             "change": "根据人工标签修订成功状态。",
                             "baseline_run_id": run_id, "planned_version": version_id,
                             "source": {"case_id": "shopping", "check_id": "outcome",
                                        "calibration_id": before["calibration_id"]}}, expected=201)
        iteration = "/iterations/" + proposal["iteration_id"]
        self.call(iteration + "/release", {}, expected=409)
        preview = self.call(iteration + "/candidate-rescore", {"version_id": version_id}, key="preview", expected=202)
        self.assertEqual(self.call(iteration + "/candidate-rescore", {"version_id": version_id},
                                  key="preview", expected=202), preview)
        rescored = self.report(preview)
        self.assertEqual(self.call(version_path)["status"], "draft")
        after = self.call(calibration_path, {"version_id": version_id, "sample_ids": [sample["sample_id"]]})
        self.assertEqual(after["snapshot_hash"], rescored["evaluator_snapshot_hash"])
        self.assertEqual(before["human_machine"]["agreement"], 0)
        self.assertEqual(after["human_machine"]["agreement"], 1)
        compared = self.call(iteration + "/compare", {"candidate_run_id": rescored["run_id"],
                             "candidate_calibration_id": after["calibration_id"]})
        self.assertEqual(compared["comparison"]["gate"], "reviewable", compared["comparison"])
        self.assertTrue(compared["comparison"]["same_execution_evidence"])
        self.assertEqual(len(self.demo.capture_headers), 2, "评分迭代不能再执行 Agent")
        self.assertEqual(self.call("/runs/" + run_id + "/report"), baseline)
        self.call(iteration + "/review", {"decision": "approve", "reviewer": "标准审核", "reason": "同证据误判已修订。"})
        self.assertEqual(self.call(version_path)["status"], "draft")
        published = self.call(iteration + "/release", {})
        self.assertEqual(published["release"]["version_id"], version_id)
        self.assertEqual(self.call(version_path)["snapshot_hash"], after["snapshot_hash"])
        self.assertEqual(self.call(version_path)["status"], "published")
