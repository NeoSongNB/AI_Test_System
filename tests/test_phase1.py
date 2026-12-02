"""Phase 1 acceptance tests and reproducible offline demo export."""

import argparse
import copy
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phase1_fixture import check, fixture_cases, fixture_records, fixture_suite, judge_fixture
from test_project_b import create_server, request

from project_b.assertions import json_equal, path_parts
from project_b.store import write_json


@contextmanager
def server(data):
    workbench = create_server(port=0, project_b_data=data)
    thread = threading.Thread(target=workbench.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield workbench.server_port
    finally:
        workbench.shutdown()
        thread.join(timeout=5)
        workbench.server_close()


def api(port, method, path, payload=None, key=None, expected=200):
    return request(port, method, "/api/v1" + path, payload, key, expected)


def run_report(port, payload, key, path="/runs"):
    job = api(port, "POST", path, payload, key, 202)
    run_id = job["run_id"]
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        status = api(port, "GET", f"/runs/{run_id}")
        if status["status"] == "completed":
            return api(port, "GET", f"/runs/{run_id}/report")
        if status["status"] == "failed":
            raise AssertionError(status)
        time.sleep(0.01)
    raise AssertionError("Run did not reach a terminal status")


def comparison(port, baseline, candidate):
    params = urlencode({"baseline_run_id": baseline["run_id"], "candidate_run_id": candidate["run_id"]})
    return api(port, "GET", "/comparisons?" + params)


def fixture_request(*, judge="off"):
    return {"suite_id": "phase1-fixture", "suite_version": "1", "mode": "fixture",
            "fixtures": fixture_records(), "repeat_count": 2, "judge_profile": judge}


def by_case(rows, identity, index=0):
    return next(row for row in rows if row["case_id"] == identity and row["repeat_index"] == index)


def by_check(row, identity):
    return next(check for check in row["checks"] if check["check_id"] == identity)


class Phase1Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)

    def test_catalog_crud_versions_and_input_isolation(self):
        with server(self.data) as port:
            draft = fixture_cases()[1]
            api(port, "POST", "/cases", draft, expected=201)
            case = api(port, "PUT", "/cases/single", {"title": "Fixture · 更新草稿"})
            self.assertEqual(case["definition"]["case_version"], "1")
            self.assertEqual(api(port, "GET", "/cases/single")["definition"]["title"], case["definition"]["title"])
            suite = {"suite_id": "catalog", "name": "Fixture · 目录", "case_ids": ["single"]}
            api(port, "POST", "/suites", suite, expected=201)
            public = api(port, "GET", "/suites/catalog/cases")["items"][0]
            self.assertEqual(public["case_version"], "1")
            self.assertNotIn("expected", public)
            self.assertNotIn("checks", public)
            self.assertNotIn("rubric", public)
            spec = api(port, "GET", "/suites/catalog/versions/1/cases/single/spec")
            self.assertEqual(spec["checks"][0]["expected"], "已确认")
            self.assertEqual(api(port, "PUT", "/cases/single", {"title": "changed"}, expected=409)["error"]["code"],
                             "CASE_FROZEN")
            api(port, "PUT", "/suites/catalog", {"domain": "tests"})
            old = run_report(port, {"suite_id": "catalog", "suite_version": "1",
                                    "mode": "fixture", "fixtures": [fixture_records()[1]]}, "freeze")
            self.assertEqual(api(port, "PUT", "/suites/catalog", {"name": "changed"}, expected=409)["error"]["code"],
                             "SUITE_FROZEN")
            api(port, "DELETE", "/suites/catalog", expected=409)
            api(port, "POST", "/cases", {**draft, "case_version": "2", "title": "Fixture · 第二版"}, expected=201)
            v2 = api(port, "POST", "/suites/catalog/versions", {"case_ids": ["single"]}, expected=201)
            self.assertEqual(v2["suite_version"], "2")
            self.assertEqual(api(port, "GET", "/suites/catalog/cases")["items"][0]["case_version"], "2")
            versions = api(port, "GET", "/suites/catalog")["versions"]
            self.assertEqual([(row["version"], row["run_count"]) for row in versions], [("2", 0), ("1", 1)])
            api(port, "DELETE", "/suites/catalog?version=2")
            api(port, "GET", "/suites/catalog?version=2", expected=404)
        with server(self.data) as port:
            self.assertEqual(api(port, "GET", "/suites/catalog")["case_ids"], ["single"])
            self.assertEqual(api(port, "GET", "/runs/" + old["run_id"] + "/report"), old)
            self.assertEqual(api(port, "GET", "/cases/single?version=2")["definition"]["title"], "Fixture · 第二版")

    def test_prephase_history_and_suite_are_readable_and_rescorable(self):
        suite_id = "legacy"
        suite = {"suite_id": suite_id, "suite_version": "1", "title": "Fixture legacy",
                 "cases": [{"case_id": "case", "title": "Case", "input": "input",
                            "checks": ["output_status"], "expected": {"status": "done"}}]}
        (self.data / "suites").mkdir()
        write_json(self.data / "suites" / "suite-legacy.1.json", suite)
        source = "a" * 32
        data = self.data / "runs" / source
        (data / "cases").mkdir(parents=True)
        row = {"case_id": "case", "workflow": "agent-legacy", "input_ref": "legacy@1/case",
               "source_task_id": "fixture-legacy", "applied_rule_version_id": "agent-legacy-v1",
               "environment_id": "fixture", "output": {"status": "done"}, "trace": [],
               "artifacts": [], "metrics": {"agent_elapsed_ms": None, "agent_tokens": None}, "error": None}
        status = {"run_id": source, "suite_id": suite_id, "suite_version": "1", "workflow": "agent-legacy",
                  "status": "completed", "evaluator_version": "project-b-records-1", "judge_profile": "off",
                  "mode": "records", "rule_version_id": "agent-legacy-v1", "created_at": "2026-12-01T00:00:00+00:00"}
        old_report = {**status, "summary": {}, "cases": [row]}
        write_json(data / "report.json", old_report)
        write_json(data / "records.json", [row])
        write_json(data / "status.json", status)
        write_json(data / "request.json", {"idempotency_key": "legacy-run", "receipt": {"digest": "past"}})
        write_json(data / "cases" / "case.json", row)
        (data / "report.html").write_bytes(b"<html>Fixture legacy report</html>")
        with server(self.data) as port:
            self.assertEqual(api(port, "GET", "/runs/" + source + "/report"), old_report)
            self.assertEqual(api(port, "GET", "/runs/" + source + "/cases/case"), row)
            self.assertEqual(api(port, "GET", "/runs/" + source + "/report?format=html"), b"<html>Fixture legacy report</html>")
            result = run_report(port, {}, "rescore-legacy", f"/runs/{source}/rescore")
            self.assertEqual(result["cases"][0]["rule_results"][0]["status"], "pass")
            self.assertEqual(api(port, "GET", "/runs/" + source + "/report"), old_report)

    def test_rule_and_record_validation(self):
        self.assertEqual(path_parts('$.output["special.key"][0]'), ["output", "special.key", 0])
        self.assertEqual(path_parts("turn:2.output.answer"), ["turns", 2, "output", "answer"])
        self.assertFalse(json_equal({"value": [True]}, {"value": [1]}))
        with server(self.data) as port:
            definition = fixture_cases()[1]
            rule = check("test", "result", "equals", "output", expected="ok")
            invalid = [{"type": "unsupported"}, {"dimension": "other"}, {"source": "expected.foo"},
                       {"source": "output..foo"}, {"source": "$"}, {"source": "output[*]"},
                       {"required": 1}, {"type": "lte", "expected": "99"}, {"type": "length_equals", "expected": -1},
                       {"expected_ref": "missing"}, {"type": "judge"}]
            for changes in invalid:
                with self.subTest(changes=changes):
                    api(port, "POST", "/cases", {**definition, "checks": [{**rule, **changes}]}, expected=422)
            del rule["expected"]
            api(port, "POST", "/cases", {**definition, "checks": [{**rule, "expected_ref": "missing"}]}, expected=422)
            api(port, "POST", "/suites", fixture_suite(), expected=201)
            for mutate in (
                lambda p: p["fixtures"][2]["turns"].reverse(),
                lambda p: p["fixtures"][2]["turns"][0].update(input={"message": "wrong"}),
                lambda p: p["fixtures"][2]["trace"].append(p["fixtures"][2]["trace"][0]),
                lambda p: p["fixtures"][2].update(observation={"trace": False}),
                lambda p: p["fixtures"][1].update(metrics={"agent_tokens": True}),
                lambda p: p["fixtures"][1].update(output="x" * (130 * 1024)),
                lambda p: p["fixtures"][1].update(case_version="2"),
                lambda p: p.update(repeat_count=0),
            ):
                payload = fixture_request()
                mutate(payload)
                api(port, "POST", "/runs", payload, "bad", expected=422)
            self.assertEqual(api(port, "GET", "/runs")["total"], 0)

    def test_end_to_end_fixture_report(self):
        with server(self.data) as port, judge_fixture() as calls:
            api(port, "POST", "/suites", fixture_suite(), expected=201)
            payload = fixture_request(judge="llm")
            payload["judge_model"] = "fixture-model-override"
            report = run_report(port, payload, "full")
            run_id = report["run_id"]
            rows, summary = report["cases"], report["summary"]
            self.assertEqual((report["finished_cases"], report["total_cases"]), (8, 8))
            self.assertEqual(report["data_kind"], "fixture")
            self.assertEqual(summary["execution"], {"completed": 6, "failed": 2, "evaluation_errors": 0})
            self.assertEqual(summary["total_cases"], 4)
            self.assertEqual(summary["cases"], {"pass": 2, "fail": 1, "unknown": 1, "na": 0})
            self.assertEqual(set(summary["dimensions"]), {"result", "retrieval", "evidence", "process", "reliability", "efficiency", "security"})
            counts = summary["checks"]
            self.assertAlmostEqual(summary["check_pass_rate"], counts["pass"] / (counts["pass"] + counts["fail"]))
            self.assertAlmostEqual(summary["decidable_coverage"], (counts["pass"] + counts["fail"]) /
                                   (counts["pass"] + counts["fail"] + counts["unknown"]))
            self.assertNotEqual(summary["case_pass_rate"], summary["check_pass_rate"])
            self.assertIsNone(summary["agent"]["agent_tokens"]["total"])
            self.assertEqual(summary["judge"]["tokens"]["total"], 500)
            self.assertAlmostEqual(summary["judge"]["cost"]["total"], 0.0012)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][1], "fixture-model-override")
            self.assertEqual(calls[0][2]["expected"], {"expected_code": "N7"})
            self.assertEqual(calls[0][2]["turns"][1]["output"], {"answer": "N7"})
            multi = by_case(rows, "multi")
            self.assertEqual(multi["judge_results"][0]["score"], 0.92)
            self.assertEqual(multi["rule_results"][0]["status"], "pass")
            self.assertEqual(multi["turns"][0]["turn_index"], 0)
            self.assertEqual(multi["trace"][0]["data"]["nested"], [True, None])
            structure = by_case(rows, "structure")
            self.assertEqual(by_check(structure, "unavailable")["status"], "unknown")
            self.assertEqual(by_check(structure, "count")["status"], "fail")
            self.assertEqual(by_check(structure, "explicit-null")["status"], "pass")
            self.assertEqual(by_case(rows, "single")["dimensions"]["retrieval"], "pass")
            self.assertEqual(by_check(by_case(rows, "single"), "unused")["status"], "na")
            detail = api(port, "GET", f"/runs/{run_id}/cases/structure")
            self.assertEqual(len(detail["attempts"]), 2)
            self.assertEqual(api(port, "GET", f"/runs/{run_id}/cases/structure?repeat_index=1")["repeat_index"], 1)
            saved = api(port, "GET", f"/runs/{run_id}/records")
            self.assertEqual(saved["source_records"], payload["fixtures"])
            self.assertEqual(len({row["source_task_id"] for row in saved["records"]}), 8)
            self.assertTrue(all(row["run_id"] == run_id for row in saved["records"]))
            self.assertTrue(all("judge" not in row for row in saved["records"]))
            html = api(port, "GET", f"/runs/{run_id}/report?format=html")
            self.assertIn(b"Fixture", html)
            self.assertIn("多轮上下文".encode(), html)
            self.assertNotIn(b"fixture-judge-key", html)

    def test_import_comparison_rescore_and_restart(self):
        rows = fixture_records()
        definition = fixture_suite()
        definition["cases"] = [row for row in definition["cases"] if row["case_id"] != "disabled"]
        rows = [row for row in rows if row.get("repeat_index", 0) == 0]
        payload = {"suite_id": definition["suite_id"], "suite_version": "1", "records": rows}
        with server(self.data) as port:
            api(port, "POST", "/suites", definition, expected=201)
            baseline = run_report(port, payload, "import")
            self.assertIsNone(baseline["rule_version_id"])
            self.assertEqual(baseline["execution_source"], "records")
            self.assertEqual(by_check(by_case(baseline["cases"], "multi"), "quality")["status"], "unknown")
            changed = copy.deepcopy(payload)
            changed["records"][-1]["output"]["items.list"].append("丙")
            candidate = run_report(port, changed, "compare")
            result = comparison(port, baseline, candidate)
            self.assertTrue(result["comparable"])
            self.assertEqual(result["fixed_failures"][0]["check_id"], "count")
            different = copy.deepcopy(changed)
            for row in different["records"]:
                row["environment_id"] = "other-fixture"
            unrelated = run_report(port, different, "different-env")
            self.assertFalse(comparison(port, baseline, unrelated)["comparable"])
            original = (self.data / "runs" / baseline["run_id"] / "records.json").read_bytes()
            baseline_path = (self.data / "runs" / baseline["run_id"] / "report.json")
            baseline_bytes = baseline_path.read_bytes()
            scoring = {"scoring": {"structure": {"expected": {"count": 2}}}}
            rescore = run_report(port, scoring, "rescore", path=f"/runs/{baseline['run_id']}/rescore")
            self.assertEqual(rescore["source_run_id"], baseline["run_id"])
            self.assertEqual(rescore["mode"], "rescore")
            self.assertNotEqual(rescore["scoring_revision"], baseline["scoring_revision"])
            self.assertEqual(by_check(by_case(rescore["cases"], "structure"), "count")["status"], "pass")
            result = comparison(port, baseline, rescore)
            self.assertEqual(result["scope"], "scoring")
            self.assertFalse(result["comparable"])
            self.assertEqual((self.data / "runs" / baseline["run_id"] / "records.json").read_bytes(), original)
            self.assertEqual(baseline_path.read_bytes(), baseline_bytes)
        with server(self.data) as port:
            self.assertEqual(api(port, "GET", f"/runs/{rescore['run_id']}/report"), rescore)
            receipt = api(port, "POST", f"/runs/{baseline['run_id']}/rescore", scoring, "rescore", 202)
            self.assertEqual(receipt["run_id"], rescore["run_id"])
            self.assertEqual(api(port, "GET", "/runs?mode=rescore")["total"], 1)

    def test_judge_bad_response_invalid_reference_and_timeout_do_not_override_rules(self):
        definition, payload = fixture_suite(), fixture_request(judge="llm")
        with server(self.data) as port:
            api(port, "POST", "/suites", definition, expected=201)
            replies = ["not JSON", json.dumps({"check_id": "quality", "status": "pass", "score": 0.95,
                                               "reason": "unsupported reference", "evidence_refs": ["output.nonexistent"]})]
            for index, reply in enumerate(replies):
                with judge_fixture(response_override=reply):
                    report = run_report(port, payload, f"judge-error-{index}")
                    row = by_case(report["cases"], "multi")
                    self.assertEqual(row["judge_results"][0]["status"], "unknown")
                    self.assertEqual(row["rule_results"][0]["status"], "pass")
            with judge_fixture() as calls, patch("project_b.judge.urllib.request.build_opener") as opener:
                opener.return_value.open.side_effect = TimeoutError
                report = run_report(port, payload, "judge-timeout")
                self.assertEqual(calls, [])
                self.assertEqual(opener.return_value.open.call_count, 2)
                self.assertEqual(by_case(report["cases"], "multi")["judge_results"][0]["status"], "unknown")
                self.assertEqual(by_case(report["cases"], "multi")["rule_results"][0]["status"], "pass")

    def test_default_judge_uses_doubao_only_and_scopes_ark_credentials(self):
        from project_b.judge import ARK_BASE_URL, DEFAULT_MODEL, Judge

        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "unused-test-key"}, clear=True):
            self.assertIsNone(Judge.from_env())
        with patch.dict(os.environ, {"ARK_API_KEY": "dummy-ark-key"}, clear=True):
            judge = Judge.from_env()
            self.assertEqual((judge.url, judge.model, judge.api), (ARK_BASE_URL + "/responses", DEFAULT_MODEL, "responses"))
            self.assertNotIn(judge.key, repr(judge))
            with patch.dict(os.environ, {"PROJECT_B_JUDGE_BASE_URL": "https://example.test/v1"}):
                self.assertIsNone(Judge.from_env())

    def test_doubao_responses_image_check_consumes_only_declared_evidence(self):
        suite = {"suite_id": "image-fixture", "name": "Fixture image", "cases": [
            {"case_id": "picture", "title": "Image evidence", "input": "Describe the expected image.",
             "checks": [check("visually-matches", "result", "judge", "output",
                              criterion="Confirm the image matches the requested subject.",
                              image_refs=["artifacts[0].ref", "output.preview"])]},
        ]}
        uri = "https://images.example.test/fixture.png"
        preview = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"
                   "AAAAC0lEQVR42mP8/x8AAwMCAO+aef0AAAAASUVORK5CYII=")
        record = {"case_id": "picture", "output": {"caption": "Candidate", "preview": preview},
                  "artifacts": [{"id": "a1", "kind": "image", "ref": uri, "version": "1"},
                                {"id": "a2", "kind": "image", "ref": "https://images.example.test/unused.png",
                                 "version": "1"}]}
        with server(self.data) as port, judge_fixture(api="responses") as calls:
            api(port, "POST", "/suites", suite, expected=201)
            params = {"suite_id": "image-fixture", "suite_version": "1", "judge_profile": "llm",
                      "records": [record], "judge_model": "doubao-seed-2-1-lite-260915"}
            report = run_report(port, params, "image")
            path, payload, data = calls[0]
            result = report["cases"][0]["judge_results"][0]
            self.assertEqual(path, "/v1/responses")
            self.assertEqual(payload["model"], params["judge_model"])
            self.assertIs(payload["stream"], False)
            self.assertIs(payload["store"], False)
            self.assertNotIn("tools", payload)
            self.assertEqual(payload["thinking"], {"type": "disabled"})
            self.assertEqual(payload["text"]["format"], {"type": "json_object"})
            self.assertEqual(payload["input"][0]["content"][1:], [
                {"type": "input_image", "image_url": uri}, {"type": "input_image", "image_url": preview}])
            self.assertEqual(data["answer"]["preview"], {"image_ref": "output.preview"})
            self.assertEqual(result["score"], 0.92)
            self.assertEqual(result["evidence_refs"], ["artifacts[0].ref"])
            self.assertEqual(report["judge_config"]["api"], "responses")
            self.assertEqual(report["summary"]["judge"]["tokens"]["total"], 250)

            for index, unusable in enumerate(([], [{**record["artifacts"][0], "ref": "https://127.0.0.1/image.png"}],
                                              [{**record["artifacts"][0], "ref": "C:/images/fixture.png"}])):
                missing = {**record, "artifacts": unusable}
                unchecked = run_report(port, {**params, "records": [missing]}, f"image-unavailable-{index}")
                self.assertEqual(unchecked["cases"][0]["judge_results"][0]["status"], "unknown")
            self.assertEqual(len(calls), 1)

        verdict = json.dumps({"check_id": "visually-matches", "status": "pass", "score": 0.8,
                              "reason": "Caption only", "evidence_refs": ["output"]})
        with server(self.data) as port, judge_fixture(api="responses", response_override=verdict):
            unsubstantiated = run_report(port, params, "invalid-vision-ref")
            self.assertEqual(unsubstantiated["cases"][0]["judge_results"][0]["status"], "unknown")

    def test_per_case_evaluator_exception_continues(self):
        from project_b import service

        original = service.evaluate
        def score(case, record, judge):
            if case["case_id"] == "interrupted":
                raise RuntimeError("Fixture evaluator failure")
            return original(case, record, judge)
        with server(self.data) as port, patch.object(service, "evaluate", side_effect=score):
            api(port, "POST", "/suites", fixture_suite(), expected=201)
            with self.assertLogs(service.LOGGER.name, level="ERROR"):
                report = run_report(port, fixture_request(), "isolation")
            self.assertEqual(report["summary"]["execution"]["evaluation_errors"], 2)
            self.assertEqual(by_case(report["cases"], "interrupted")["evaluation_error"]["code"], "CASE_EVALUATION_FAILED")
            self.assertEqual(by_case(report["cases"], "single")["case_status"], "pass")


def demo(output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as data, server(data) as port, judge_fixture() as calls:
        api(port, "POST", "/suites", fixture_suite(), expected=201)
        initial = run_report(port, fixture_request(judge="llm"), "demo-fixture")
        raw = [row for row in fixture_records() if row.get("repeat_index", 0) == 0]
        imported = run_report(port, {"suite_id": "phase1-fixture", "suite_version": "1", "records": raw}, "demo-import")
        rescore = run_report(port, {"scoring": {"structure": {"expected": {"count": 2}}}},
                             "demo-rescore", f"/runs/{initial['run_id']}/rescore")
        for name, report in (("fixture", initial), ("imported", imported), ("rescored", rescore)):
            write_json(output / f"{name}-report.json", report)
            html = api(port, "GET", "/runs/" + report["run_id"] + "/report?format=html")
            (output / f"{name}-report.html").write_bytes(html)
        write_json(output / "scoring-comparison.json", comparison(port, initial, rescore))
        print(f"Fixture report: {initial['summary']['total_attempts']} attempts, {len(calls)} loopback judge calls")
        print(f"Exported: {output.resolve()}")


if __name__ == "__main__":
    if "--demo" in sys.argv:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--demo", type=Path, required=True)
        demo(parser.parse_args().demo)
    else:
        unittest.main()
