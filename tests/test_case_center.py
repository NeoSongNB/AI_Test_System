"""Case Center acceptance and regression tests against the local HTTP API."""

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from examples.mock_agents.configure import shopping_config
from project_b.data import normalize_case
from project_b.store import read_json, write_json
from test_phase1 import api, run_report, server


CENTER = "/case-center"
DRAFT = CENTER + "/suites/returns/versions/1"
CHECK = {"check_id": "answer", "type": "equals", "dimension": "result", "source": "output.status",
         "expected_ref": "status", "required": True}
CASE = {"case_id": "refund", "title": "库存退款", "input": {"message": "确认库存退款"},
        "scenario": "购物售后", "evaluation_scope": "process", "case_type": "bad",
        "context": {"order": "ORD-1"}, "environment": {"public": {"locale": "zh-CN"}, "sandbox": "staging"},
        "expected_behavior": "查询库存", "expected_outcome": {"status": "ok"},
        "expected": {"status": "ok"}, "checks": [CHECK]}


@contextmanager
def mock_http(callback):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            data = json.dumps(callback(self.path, payload)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as local:
        thread = Thread(target=local.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield local.server_port
        finally:
            local.shutdown()
            thread.join()


class CaseCenterTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)

    @staticmethod
    def draft(port, **extra):
        return api(port, "POST", CENTER + "/suites", {
            "suite_id": "returns", "title": "库存退款回归", "scenario": "购物售后", "evaluation_scope": "process",
            "case_type": "bad", "tags": ["库存"], **extra,
        }, expected=201)

    def hash_files(self, run_id):
        return {name: (self.data / "runs" / run_id / name).read_bytes()
                for name in ("suite.json", "report.json", "records.json")}

    def test_publish_diff_snapshot_and_legacy_compatibility(self):
        with server(self.data) as port:
            api(port, "POST", "/suites", {"suite_id": "legacy", "title": "历史评测集", "cases": [CASE]}, expected=201)
            api(port, "POST", CENTER + "/runs", {"suite_id": "legacy", "suite_version": "1"}, "legacy-new", 409)
            reference = {**CASE, "rubric_refs": [{"rule_version_id": "agent-legacy-v1"}]}
            api(port, "POST", "/cases", reference, expected=201)
            api(port, "POST", "/cases", {**reference, "case_version": "2", "title": "库存退款二版"}, expected=201)
            self.draft(port, case_refs=[{"case_id": "refund", "case_version": "1"}])
            items = api(port, "GET", CENTER + "/suites?evaluation_scope=process&case_type=bad&tag=%E5%BA%93%E5%AD%98")
            self.assertEqual([(row["suite_id"], row["lifecycle"]) for row in items["items"]], [("returns", "draft")])
            payload = {"suite_id": "returns", "suite_version": "1", "mode": "records",
                       "records": [{"case_id": "refund", "source_task_id": "trial-1", "output": {"status": "ok"}}]}
            for path in ("/runs", CENTER + "/runs"):
                api(port, "POST", path, payload, "draft-run", 409)
            self.assertEqual(api(port, "GET", DRAFT + "/members")["items"][0]["case_version"], "1")
            self.assertEqual(api(port, "POST", DRAFT + "/publish", {})["lifecycle"], "published")
            api(port, "PUT", DRAFT, {"title": "不可修改"}, expected=409)
            api(port, "PUT", "/suites/returns", {"version": "1", "title": "也不可修改"}, expected=409)
            api(port, "DELETE", "/suites/returns?version=1", expected=409)
            api(port, "PUT", "/cases/refund", {"case_version": "1", "title": "不能改"}, expected=409)
            report = run_report(port, payload, "published-run", CENTER + "/runs")
            run_id = report["run_id"]
            frozen = self.hash_files(run_id)
            snapshot = read_json(self.data / "runs" / run_id / "suite.json")["scoring_snapshot"]
            self.assertEqual(snapshot["rules"]["agent-legacy-v1"]["workflow"], "agent-legacy")
            case = snapshot["cases"][0]
            self.assertEqual((case["case_version"], case["expected_outcome"], report["cases"][0]["case_status"]),
                             ("1", {"status": "ok"}, "pass"))
            saved = api(port, "POST", CENTER + "/suites/returns/versions", {"base_version": "1"}, expected=201)
            self.assertEqual((saved["lifecycle"], saved["base_version"]), ("draft", "1"))
            second = CENTER + "/suites/returns/versions/2"
            for action, version in (("remove", "1"), ("add", "2")):
                api(port, "PUT", second + "/members", {"action": action, "case_id": "refund", "case_version": version})
            diff = api(port, "GET", second + "/diff?base_version=1")
            self.assertEqual(diff["changed"][0]["fields"], ["case_version", "title"])
            exported = api(port, "GET", second + "/export")
            copied = {**exported, "suite_id": "copy"}
            self.assertEqual(api(port, "POST", CENTER + "/suites/validate", copied)["cases"][0]["case_version"], "2")
            api(port, "POST", CENTER + "/suites", copied, expected=201)
            self.assertEqual(self.hash_files(run_id), frozen)
        with server(self.data) as port:
            self.assertEqual(api(port, "GET", DRAFT)["lifecycle"], "published")
            self.assertEqual(api(port, "GET", f"/runs/{run_id}/report"), report)
            self.assertEqual(self.hash_files(run_id), frozen)

    def test_multiturn_http_only_receives_public_fields(self):
        received = []

        def echo(_, payload):
            received.append(payload)
            return {"result": {"status": "ok"}}

        with mock_http(echo) as agent_port, server(self.data) as port:
            config = shopping_config(agent_port)
            config["request"]["input_mapping"] = {
                "task": "case.input", "context": "case.context", "environment": "case.environment", "turn": "turn.input",
            }
            config["response"] = {"output_path": "$.result"}
            denied = {**config, "request": {**config["request"], "input_mapping": {"secret": "case.environment.expected_outcome"}}}
            api(port, "POST", "/agents", denied, "unsafe-mapping", 422)
            api(port, "POST", "/agents", config, "agent", 201)
            case = {**CASE, "input": {"job": "refund", "rubric_refs": ["private"]},
                    "turns": [{"message": "first", "expected_behavior": "private"}, {"message": "second"}],
                    "context": {"order": "ORD-1", "metadata": {"provenance": {"hidden": True}, "name": "refund"}},
                    "environment": {"public": {"locale": "zh-CN", "expected_outcome": "private"},
                                    "private": {"token": "private-env"}},
                    "provenance": {"run_id": "private-run"}}
            self.draft(port, cases=[case])
            api(port, "POST", DRAFT + "/publish", {})
            report = run_report(port, {"suite_id": "returns", "suite_version": "1", "mode": "external_http",
                                       "agent_id": config["agent_id"], "agent_config_version": "1"}, "multi", CENTER + "/runs")
            self.assertEqual(report["cases"][0]["case_status"], "pass")
            self.assertEqual(len(received), 2)
            session = received[0]["conversation"]
            for index, body in enumerate(received):
                self.assertEqual(body, {"task": {"job": "refund"}, "turn": {"message": ["first", "second"][index]},
                                        "context": {"order": "ORD-1", "metadata": {"name": "refund"}},
                                        "environment": {"locale": "zh-CN"}, "conversation": session})

    def test_offline_evidence_review_dedup_and_draft_inclusion(self):
        with server(self.data) as port:
            self.draft(port)
            api(port, "POST", "/suites", {"suite_id": "records", "title": "提交记录", "cases": [CASE]}, expected=201)
            payload = {"suite_id": "records", "suite_version": "1", "mode": "records",
                       "records": [{"case_id": "refund", "source_task_id": "trial-4", "environment_id": "staging",
                                    "output": {"status": "wrong"},
                                    "trace": [{"id": "event-1", "seq": 0, "type": "tool_call",
                                               "data": {"trace_id": "trace-7", "name": "stock"}}]}]}
            report = run_report(port, payload, "records")
            entry = {"source": "offline", "run_id": report["run_id"], "case_id": "refund", "repeat_index": 0}
            first = api(port, "POST", CENTER + "/candidates", entry, expected=201)
            self.assertEqual(api(port, "POST", CENTER + "/candidates", entry)["id"], first["id"])
            self.assertEqual((first["source"]["trial_id"], first["source"]["trace_id"]), ("trial-4", "trace-7"))
            self.assertEqual(first["evidence"]["output"], {"status": "wrong"})
            self.assertEqual((first["case"]["case_type"], first["case"]["expected"]), ("bad", {"status": "ok"}))
            manual = {"source": "manual", "case": {**first["case"], "case_id": "same-task"},
                      "evidence": {"output": {"status": "wrong"}, "trace": []}}
            dup = api(port, "POST", CENTER + "/candidates", manual, expected=201)
            self.assertEqual(dup["duplicates"], [{"candidate_id": first["id"]}])
            separate = {**manual, "case": {**manual["case"], "case_id": "other-env",
                                         "environment": {"public": {"locale": "en-US"}}}}
            other = api(port, "POST", CENTER + "/candidates", separate, expected=201)
            self.assertEqual(other["duplicates"], [])
            path = CENTER + "/candidates/" + first["id"]
            approved = {"action": "approve", "revision": 1, "suite": {"suite_id": "returns", "suite_version": "1"}}
            api(port, "PUT", path, approved, expected=409)
            approved["duplicate_reason"] = "保留可追溯的运行样本"
            done = api(port, "PUT", path, approved)
            self.assertEqual(done["status"], "approved")
            self.assertEqual(api(port, "PUT", path, approved)["status"], "approved")
            api(port, "PUT", path, {**approved, "revision": 2}, expected=409)
            api(port, "PUT", CENTER + "/candidates/" + dup["id"],
                {"action": "reject", "revision": 1, "reason": "已保留可追溯样本"})
            api(port, "POST", DRAFT + "/publish", {})
        with server(self.data) as port:
            self.assertEqual(api(port, "GET", CENTER + "/candidates?status=approved")["total"], 1)
            suite_case = api(port, "GET", DRAFT + "/export")["cases"][0]
            self.assertEqual(suite_case["provenance"]["trace_id"], "trace-7")
            api(port, "PUT", CENTER + "/candidates/" + other["id"],
                {"action": "approve", "revision": 1, "suite": {"suite_id": "returns", "suite_version": "1"}}, expected=409)
            api(port, "GET", "/cases/other-env", expected=404)

    def test_generation_validation_regeneration_and_confirmed_import(self):
        calls = []
        bad_response = False

        def generate(path, payload):
            task = json.loads(payload["messages"][1]["content"])
            calls.append((path, payload["model"], task))
            sample = {"title": "查询退款", "input": "确认库存", "expected_outcome": "有答复",
                      "expected": {"status": "ok"}, "checks": [CHECK]}
            if bad_response:
                sample.pop("checks")
            return {"choices": [{"message": {"content": json.dumps({"cases": [sample] * task["数量"]})}}]}

        with mock_http(generate) as model_port, server(self.data) as port, patch.dict("os.environ", {
            "PROJECT_B_CASE_GENERATOR_BASE_URL": f"http://127.0.0.1:{model_port}/v1",
            "PROJECT_B_CASE_GENERATOR_API_KEY": "test-config-local-only",
            "PROJECT_B_CASE_GENERATOR_MODEL": "mock-case-generator",
            "PROJECT_B_CASE_GENERATOR_API": "chat_completions",
        }):
            draft = {"task": "确认退款", "template": "single", "count": 2, "case_type": "challenge", "evaluation_scope": "end_to_end"}
            path = CENTER + "/cases/generate"
            batch = api(port, "POST", path, draft)["items"]
            edited = {**batch[0], "title": "人工补充说明"}
            replacement = api(port, "POST", path, {**draft, "count": 1, "regenerate": edited})["items"][0]
            self.assertEqual(replacement["case_id"], edited["case_id"])
            self.assertEqual(calls[1][2]["改写这条候选"]["title"], "人工补充说明")
            self.assertTrue(all(path == "/v1/chat/completions" and model == "mock-case-generator" for path, model, _ in calls))
            self.assertEqual(api(port, "GET", "/cases")["total"], 0)
            invalid = {**batch[1], "checks": ["unknown-check"]}
            api(port, "POST", CENTER + "/cases/import", [edited, invalid], expected=422)
            self.assertEqual(api(port, "GET", "/cases")["total"], 0)
            api(port, "POST", CENTER + "/cases/validate", batch)
            api(port, "POST", CENTER + "/cases/import", [edited, batch[1]], expected=201)
            self.assertEqual(api(port, "GET", "/cases")["total"], 2)
            api(port, "POST", CENTER + "/candidates", {"source": "feedback", "case": edited, "evidence": {"output": "ok"}}, expected=422)
            self.assertEqual(api(port, "GET", "/suites")["total"], 0)
            bad_response = True
            api(port, "POST", path, draft, expected=502)
            self.assertEqual(len(calls), 3)

    def test_pending_multi_file_transaction_recovers_on_restart(self):
        with server(self.data):
            pass
        case = normalize_case(CASE)
        version = {"definition": case, "created_at": "test", "updated_at": "test"}
        other = {**case, "case_id": "other"}
        write_json(self.data / ".case-center-transaction.json", {
            "cases/refund.json": {"1": version}, "cases/other.json": {"1": {**version, "definition": other}},
        })
        with server(self.data) as port:
            self.assertEqual(api(port, "GET", "/cases/refund")["definition"], case)
            self.assertEqual(api(port, "GET", "/cases/other")["definition"], other)
            self.assertFalse((self.data / ".case-center-transaction.json").exists())


if __name__ == "__main__":
    unittest.main()
