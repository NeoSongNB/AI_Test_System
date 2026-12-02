"""Contract, historical snapshots and read-only explanation acceptance."""

import copy
import hashlib
import tempfile
import unittest
from pathlib import Path

from phase1_fixture import check, fixture_suite, fixture_records, judge_fixture
from test_phase1 import api, comparison, fixture_request, run_report, server
from project_b.explainability import resolve
from project_b.store import read_json, write_json


def definition():
    case = {"case_id": "order", "title": "商品选择", "description": "选择第二款商品。",
            "input": {"message": "购买第二款"}, "expected": {"product": "P102"},
            "checks": [
                check("product", "result", "equals", "output.id", expected_ref="expected.product"),
                check("null", "result", "equals", 'output["null.value"]', expected=None),
                check("zero", "result", "equals", "output.zero", expected=0),
                check("false", "result", "equals", "output.flag", expected=False),
                check("empty", "result", "equals", "output.empty", expected=""),
                check("absence", "evidence", "exists", "output.missing", expected=False),
                check("length", "process", "length_equals", "trace", expected=1),
                check("tool", "process", "equals", "trace[0].data.tool", expected="get_product"),
                check("tokens", "efficiency", "lte", "metrics.agent_tokens", expected=100),
                check("not-needed", "security", "exists", "output.permission", applicable=False),
            ]}
    case["explainability"] = {"version": "1", "scenario_goal": "核对返回结果及实际证据。",
                               "checks": {"product": {"name": "商品选择正确", "purpose": "核对用户指定商品 <b>文字</b>"},
                                          "not-needed": {"name": "权限检查", "purpose": "权限不适用于该 Case",
                                                         "applicability_reason": "该场景无需额外授权。"}}}
    return {"suite_id": "explainability", "title": "解释测试", "cases": [case]}


def fixtures():
    return [{"case_id": "order", "repeat_index": index,
             "output": {"id": product, "null.value": None, "zero": 0, "flag": False, "empty": ""},
             "trace": [{"id": "tool-1", "seq": 4, "type": "tool_call", "data": {"tool": "get_product"}}]}
            for index, product in enumerate(("P102", "P101"))]


def explanation(port, run, index=None):
    return api(port, "GET", f"/runs/{run['run_id']}/cases/order/explanation" + (f"?repeat_index={index}" if index is not None else ""))


def checks(explanation, index=0):
    return {row["check_id"]: row for row in explanation["attempts"][index]["checks"]}


class ExplainabilityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_metadata_validation_public_input_isolation_and_versioning(self):
        suite = definition()
        with server(self.root) as port:
            preview = api(port, "POST", "/suites/validate", suite)
            self.assertEqual(api(port, "GET", "/suites")["total"], 0)
            self.assertTrue(preview["warnings"])
            self.assertEqual(preview["cases"][0]["checks"][0]["target"]["value"], "P102")
            for mutation, path in [
                ({"version": "2"}, "explainability.version"),
                ({"version": "1", "checks": {"alien": {"name": "x"}}}, "explainability.checks.alien"),
                ({"version": "1", "checks": {"product": {"purpose": " "}}}, "explainability.checks.product.purpose"),
                ({"version": "1", "checks": {"product": {"applicability_reason": "x"}}}, "explainability.checks.product.applicability_reason"),
            ]:
                bad = copy.deepcopy(suite)
                bad["cases"][0]["explainability"] = mutation
                response = api(port, "POST", "/suites/validate", bad, expected=422)
                self.assertEqual(response["error"]["details"]["violations"][0]["path"], path)
            api(port, "POST", "/cases", suite["cases"][0], expected=201)
            api(port, "POST", "/suites", {"suite_id": "explainability", "title": "测试", "case_ids": ["order"]}, expected=201)
            api(port, "POST", "/suites", {"suite_id": "explainability", "title": "测试", "case_ids": ["order"]}, expected=200)
            row = api(port, "GET", "/suites/explainability/cases")["items"][0]
            for key in ("expected", "checks", "explainability", "explanation"):
                self.assertNotIn(key, row)
            spec = api(port, "GET", "/suites/explainability/versions/1/cases/order/spec")
            self.assertEqual(spec["explainability"], suite["cases"][0]["explainability"])
            api(port, "POST", "/suites/explainability/versions", {"base_version": "1"}, expected=201)
            v2 = api(port, "GET", "/suites/explainability/versions/2/cases/order/spec")
            self.assertEqual(v2["explainability"], spec["explainability"])

    def test_verdicts_snapshots_and_metadata_rescore(self):
        suite = definition()
        with server(self.root) as port:
            api(port, "POST", "/suites", suite, expected=201)
            run = run_report(port, {"suite_id": "explainability", "suite_version": "1", "mode": "fixture",
                                    "repeat_count": 2, "fixtures": fixtures()}, "run")
            projected = explanation(port, run)
            self.assertEqual(projected["context_origin"], "run_snapshot")
            first, second = checks(projected), checks(projected, 1)
            self.assertEqual(first["product"]["target"]["value"], "P102")
            self.assertEqual(first["product"]["actual"]["value"], "P102")
            self.assertEqual(second["product"]["actual"]["value"], "P101")
            self.assertEqual((first["product"]["status"], second["product"]["status"]), ("pass", "fail"))
            self.assertEqual(first["product"]["purpose"], "核对用户指定商品 <b>文字</b>")
            self.assertIsNone(first["null"]["actual"]["value"])
            self.assertIs(type(first["false"]["actual"]["value"]), bool)
            self.assertEqual(first["zero"]["actual"]["value"], 0)
            self.assertEqual(first["empty"]["actual"]["value"], "")
            self.assertEqual(first["absence"]["actual"], {"state": "missing", "exists": False})
            self.assertEqual(first["length"]["actual"]["length"], 1)
            self.assertEqual(first["tool"]["evidence"][0]["trace_event_id"], "tool-1")
            self.assertEqual(first["tokens"]["actual"]["state"], "unobserved")
            self.assertEqual(first["not-needed"]["status"], "na")
            self.assertEqual(first["not-needed"]["actual"]["state"], "not_applicable")
            self.assertEqual(explanation(port, run, 1)["attempts"][0]["repeat_index"], 1)
            for actual, record in zip(projected["attempts"], run["cases"]):
                raw = {check["check_id"]: check for check in record["checks"]}
                for item in actual["checks"]:
                    for key in ("status", "reason", "evidence_refs"):
                        self.assertEqual(item[key], raw[item["check_id"]][key])
            self.assertEqual(run["case_contexts"]["order"]["checks"][0]["target"]["value"], "P102")
            directory = self.root / "runs" / run["run_id"]
            hashes = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
                      for name in ("records.json", "report.json", "report.html", "suite.json")}
            html = api(port, "GET", f"/runs/{run['run_id']}/report?format=html").decode()
            self.assertIn("商品选择正确", html)
            self.assertIn("预期值", html)
            self.assertIn("&lt;b&gt;文字&lt;/b&gt;", html)
            self.assertNotIn("<b>文字</b>", html)
            metadata_only = copy.deepcopy(suite["cases"][0]["explainability"])
            metadata_only["checks"]["product"]["name"] = "新的检查名称"
            renamed = run_report(port, {"scoring": {"order": {"explainability": metadata_only}}}, "rename",
                                 f"/runs/{run['run_id']}/rescore")
            self.assertEqual(renamed["scoring_revision"], run["scoring_revision"])
            self.assertEqual(renamed["summary"], run["summary"])
            self.assertEqual(checks(explanation(port, renamed))["product"]["name"], "新的检查名称")
            changed = run_report(port, {"scoring": {"order": {"expected": {"product": "P101"}}}}, "change",
                                 f"/runs/{run['run_id']}/rescore")
            self.assertEqual(checks(explanation(port, changed))["product"]["target"]["value"], "P101")
            self.assertIsNone(checks(explanation(port, changed))["product"]["purpose"])
            self.assertEqual(checks(explanation(port, changed))["not-needed"]["name"], "权限检查")
            self.assertEqual(comparison(port, run, changed)["scope"], "scoring")
            self.assertEqual(checks(explanation(port, run))["product"]["target"]["value"], "P102")
            for name, digest in hashes.items():
                self.assertEqual(hashlib.sha256((directory / name).read_bytes()).hexdigest(), digest)
        with server(self.root) as port:
            self.assertEqual(checks(explanation(port, run))["product"]["name"], "商品选择正确")

    def test_history_without_snapshot_uses_only_persisted_result(self):
        with server(self.root) as port:
            api(port, "POST", "/suites", definition(), expected=201)
            run = run_report(port, {"suite_id": "explainability", "suite_version": "1", "mode": "fixture",
                                    "repeat_count": 2, "fixtures": fixtures()}, "history")
            directory = self.root / "runs" / run["run_id"]
            (directory / "suite.json").unlink()
            report = read_json(directory / "report.json")
            report.pop("case_contexts")
            report.pop("explanation_version")
            write_json(directory / "report.json", report)
            result = explanation(port, run)
            self.assertEqual(result["context_origin"], "persisted_result")
            self.assertEqual(checks(result)["product"]["target"]["state"], "unavailable")
            self.assertEqual(checks(result)["product"]["actual"]["value"], "P102")
            self.assertEqual(checks(result)["product"]["status"], "pass")

    def test_observed_paths_distinguish_null_missing_and_trace(self):
        record = {"trace": [], "output": {"a.b": None}, "observation": {"trace": False, "input_output": True},
                  "turns": [{"input": "one", "output": {"answer": "ok"}, "observed_output": True}]}
        self.assertEqual(resolve(record, 'output["a.b"]'), {"state": "observed", "value": None})
        self.assertEqual(resolve(record, "output.absent"), {"state": "missing"})
        self.assertEqual(resolve(record, "trace"), {"state": "unobserved"})
        self.assertEqual(resolve(record, "turn:0.output.answer")["value"], "ok")
        self.assertEqual(resolve(record, "trace:missing"), {"state": "unobserved"})
        self.assertEqual(resolve({**record, "observation": {"trace": True}}, "trace")["value"], [])

    def test_judge_does_not_receive_explainability(self):
        suite = fixture_suite()
        case = next(row for row in suite["cases"] if row["case_id"] == "multi")
        case["explainability"] = {"version": "1", "checks": {"quality": {"name": "名称", "purpose": "private-metadata"}}}
        with server(self.root) as port, judge_fixture() as calls:
            api(port, "POST", "/suites", suite, expected=201)
            run = run_report(port, fixture_request(judge="llm"), "judge")
            self.assertTrue(calls)
            self.assertFalse(any("private-metadata" in str(call) or "explainability" in str(call) for call in calls))
            result = api(port, "GET", f"/runs/{run['run_id']}/cases/multi/explanation")
            self.assertEqual(result["context"]["checks"][1]["purpose"], "private-metadata")


if __name__ == "__main__":
    unittest.main()
