"""Online checks against the persistent workspace and Collector protocol."""

from contextlib import ExitStack, contextmanager
from importlib.util import find_spec
import json
from sqlite3 import OperationalError
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import sleep
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from examples.mock_agents.configure import shopping_config
from examples.mock_agents.shopping_agent_server import create_mock
from examples.seven_dimensions.server import create_server
from project_b.checks import EVALUATOR_VERSION
from project_b.online_metrics import health, now_seconds, timestamp, trace_stats
from project_b.online_service import COLLECTION_IDLE_SECONDS, OnlineCenter, policy_matches, scoring, snapshot
from project_b.service import Backend, fingerprint
from project_b.store import ApiError
from sdk.python.src.project_b_agent_sdk import Client
from test_phase1 import api

COLLECTOR = find_spec("project_b.trace_store") is not None
CASE_CENTER = find_spec("project_b.case_center") is not None
# Per-run test credential used only for the localhost SDK protocol.
AGENT = "online-shopping-test"
MISSING = object()


@contextmanager
def serve(server):
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()


def check(identity="shopping-quality", *, source="output.received.message", **kwargs):
    return {"check_id": identity, "dimension": "result", "type": "equals", "required": True, "source": source,
            **(kwargs or {"expected": "符合"})}


def frozen_policy(revision=1):
    return {"id": "policy", "revision": revision, "mode": "condition", "filters": {}, "hourly_limit": 2, "daily_limit": 4,
            "auto_candidate": False, "timeout_ms": 500,
            "evaluator": {"engine_version": EVALUATOR_VERSION, "version": "frozen", "checks": [check()]}}


def trace(*, output=MISSING, task_id="task-1"):
    when = timestamp(now_seconds())
    root = {"name": "购物", "type": "agent", "source": "sdk", "span_id": "agent-span", "parent_span_id": None,
            "status": "ok", "duration_ms": 8, "input": {"message": "测试"},
            "metadata": {"usage": {"total_tokens": 12}}}
    if output is not MISSING:
        root["output"] = output
    return {"agent_id": AGENT, "agent_version": "1", "trace_id": "trace-1", "created_at": when, "start_time": when,
            "end_time": when, "received_end_at": when, "duration_ms": 8, "sources": ["sdk"],
            "execution_status": "ok", "collection_status": "complete", "spans": [root],
            "metadata": {"task_id": task_id, "task_type": "shopping", "environment_id": "sandbox"}}


class OnlineCoreTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.root = Path(resources.enter_context(TemporaryDirectory()))
        self.backend = Backend(self.root, Lock())
        resources.callback(self.backend.close)
        self.center = OnlineCenter(self.root, self.backend, background=False)
        resources.callback(self.center.close)
        self.when = now_seconds()
        self.policy = frozen_policy()
        self.raw = trace(output={"received": {"message": "实际回答"}})
        with self.center.store.connect(write=True) as db:
            db.execute("INSERT INTO configurations VALUES (?,?,?,?)",
                       ("policy", self.policy["id"], self.policy["revision"], json.dumps(self.policy)))

    def make_snapshot(self, raw=None):
        raw = raw or self.raw
        row = trace_stats(raw)
        return snapshot(row["online_execution_id"], [row], [raw])

    def enqueue(self):
        with self.center.store.connect(write=True) as db:
            return self.center.enqueue(db, self.policy, self.make_snapshot(), self.when)

    def test_metrics_unknown_and_percentile(self):
        rows = [trace_stats(trace()) for _ in range(3)]
        rows[0].update(duration=10, tokens=None)
        rows[1].update(duration=30, tokens=None)
        rows[2].update(duration=None, tokens=12)
        result = health(rows, 60)
        self.assertEqual(result["p95"]["value"], 29)
        self.assertEqual(result["p95"]["valid"], 2)
        self.assertEqual(result["tokens"]["value"], 12)
        self.assertEqual(result["tokens"]["coverage"], 1 / 3)
        self.assertIsNone(result["cost"]["value"])

    def test_conditions_and_task_grouping(self):
        a = trace_stats(trace())
        b = trace_stats(dict(trace(), trace_id="b"))
        self.assertEqual(a["online_execution_id"], b["online_execution_id"])
        self.assertNotEqual(a["online_execution_id"], trace_stats(trace(task_id=None))["online_execution_id"])
        self.assertFalse(policy_matches(a, {"filters": {"min_tokens": 20}}))
        self.assertTrue(policy_matches(a, {"filters": {"versions": ["1"], "min_tokens": 12, "status": "ok"}}))

    def test_abandoned_sdk_trace_can_be_sampled_without_guessing_outcome(self):
        unfinished = {**trace(), "collection_status": "collecting", "execution_status": None,
                      "updated_at": timestamp(self.when - 30), "end_time": None, "received_end_at": None}
        policy = {**self.policy, "agent_id": AGENT, "enabled": True, "mode": "anomaly",
                  "ratio": 1, "lookback_hours": 1}
        with self.center.store.connect(write=True) as db:
            db.execute("UPDATE configurations SET body=? WHERE kind='policy'", (json.dumps(policy),))
        window = {"end": timestamp(self.when + COLLECTION_IDLE_SECONDS + 2)}
        with patch("project_b.online_service.read_traces", return_value=[unfinished]):
            self.center.sample(self.when + COLLECTION_IDLE_SECONDS - 31)
            self.assertEqual(self.center.evaluations(window)[1], 0)
            self.center.sample(self.when + COLLECTION_IDLE_SECONDS)
            self.center.sample(self.when + COLLECTION_IDLE_SECONDS + 1)
        self.assertTrue(self.center.work_one())
        rows, total = self.center.evaluations(window)
        self.assertEqual(total, 1)
        detail = self.center.evaluation(rows[0]["evaluation_id"])
        self.assertEqual((detail["quality"], detail["evidence_status"]), ("unknown", "partial"))
        self.assertIsNone(detail["execution_status"])

    def test_missing_evidence_is_unknown_and_no_judge(self):
        frozen = self.make_snapshot(trace())
        evaluator = {**self.policy["evaluator"], "checks": [check(), check("reference", expected_ref="gold"),
                     dict(check("disabled"), applicable=False)]}
        result = scoring(frozen, evaluator, self.policy)
        self.assertEqual([item["status"] for item in result["rubric_results"]], ["unknown", "unknown", "na"])
        self.assertEqual(result["judge_usage"]["calls"], 0)
        self.assertEqual(frozen["execution_status"], "ok")

    def test_idempotence_review_rescore_and_frozen_evaluator(self):
        identity = self.enqueue()
        self.assertIsNone(self.enqueue())
        with self.center.store.connect(write=True) as db:
            changed = {**self.policy, "revision": 2, "evaluator": {**self.policy["evaluator"], "checks": [
                check(expected="实际回答")]}}
            db.execute("INSERT INTO configurations VALUES (?,?,?,?)", ("policy", "policy", 2, json.dumps(changed)))
        self.center.work_one()
        result = self.center.evaluation(identity)
        self.assertEqual((result["status"], result["quality"], result["execution_status"]), ("completed", "fail", "ok"))
        review = self.center.change_evaluation(identity, "review", "review", {"reason": "feedback_conflict"})
        self.assertEqual(review, self.center.change_evaluation(identity, "review", "review", {"reason": "feedback_conflict"}))
        repeat = self.center.change_evaluation(identity, "rescore", "rescore", {})[1]["evaluation_id"]
        self.assertNotEqual(identity, repeat)
        self.assertEqual(repeat, self.center.change_evaluation(identity, "rescore", "rescore", {})[1]["evaluation_id"])
        with self.center.store.connect() as db:
            self.assertFalse(self.center.capacity(db, self.policy, self.when))
        self.center.work_one()
        self.assertEqual(self.center.evaluation(repeat)["evaluator_version"], result["evaluator_version"])

    def test_rescore_with_selected_policy_keeps_evidence_and_original_verdict(self):
        identity = self.enqueue()
        self.assertTrue(self.center.work_one())
        original = self.center.evaluation(identity)
        revised = {**self.policy, "revision": 2, "evaluator": {**self.policy["evaluator"],
                   "version": "revised", "checks": [check(expected="实际回答")]}}
        incompatible = {**revised, "revision": 3, "agent_id": "some-other-agent"}
        with self.center.store.connect(write=True) as db:
            db.execute("INSERT INTO configurations VALUES (?,?,?,?)",
                       ("policy", revised["id"], 2, json.dumps(revised)))
        self.assertEqual(self.center.evaluation(identity)["rescore_policy_revision"], 2)
        with self.center.store.connect(write=True) as db:
            db.execute("INSERT INTO configurations VALUES (?,?,?,?)",
                       ("policy", incompatible["id"], 3, json.dumps(incompatible)))
        self.assertNotIn("rescore_policy_revision", self.center.evaluation(identity))
        with self.assertRaises(ApiError) as error:
            self.center.change_evaluation(identity, "rescore", "other-agent", {"policy_revision": 3})
        self.assertEqual(error.exception.body["error"]["code"], "RESCORE_SCOPE_CHANGED")
        request = {"policy_revision": 2}
        response = self.center.change_evaluation(identity, "rescore", "new-policy", request)
        self.assertEqual(response, self.center.change_evaluation(identity, "rescore", "new-policy", request))
        self.assertTrue(self.center.work_one())
        child = self.center.evaluation(response[1]["evaluation_id"])
        self.assertEqual((child["quality"], child["policy_revision"], child["evaluator_version"]),
                         ("pass", 2, "revised"))
        self.assertEqual((child["parent_id"], child["evidence_snapshot_id"]),
                         (identity, original["evidence_snapshot_id"]))
        self.assertEqual(self.center.evaluation(identity)["quality"], "fail")

    def test_scheduler_keeps_sampling_if_cleanup_fails(self):
        moments = [self.when, self.when + 5, self.when + 60]
        with (
            patch.object(self.center, "stop") as stop,
            patch.object(self.center, "sample") as sample,
            patch.object(self.center, "check_rules") as check_rules,
            patch.object(self.center, "run_patrols") as run_patrols,
            patch.object(self.center, "cleanup", side_effect=[OperationalError("database busy"), None]) as cleanup,
            patch("project_b.online_service.now_seconds", side_effect=moments),
            self.assertLogs("project_b.online_service", level="ERROR") as logs,
        ):
            stop.is_set.side_effect = [False, False, False, True]
            self.center.schedule_loop()
        for task in (sample, check_rules, run_patrols):
            self.assertEqual([call.args[0] for call in task.call_args_list], moments)
        self.assertEqual([call.args[0] for call in cleanup.call_args_list], [moments[0], moments[2]])
        self.assertIn("Online cleanup failed: OperationalError", logs.output[0])

    def test_retry_timeout_and_restart_recovery(self):
        identity = self.enqueue()
        with patch("project_b.online_service.scoring", side_effect=ValueError):
            self.assertTrue(self.center.work_one())
        self.assertEqual(self.center.evaluation(identity)["status"], "pending")
        with self.center.store.connect(write=True) as db:
            db.execute("UPDATE evaluations SET state='running' WHERE id=?", (identity,))
        self.center.close()
        center = OnlineCenter(self.root, self.backend, background=False)
        self.addCleanup(center.close)
        self.assertEqual(center.evaluation(identity)["status"], "pending")
        with patch("project_b.online_service.scoring", side_effect=lambda *_: sleep(.65)):
            center.work_one()
        result = center.evaluation(identity)
        self.assertEqual((result["status"], result["error"], result["execution_status"]),
                         ("failed", "EVALUATION_TIMEOUT", "ok"))
        self.assertEqual(result["attempts"], 2)

    def test_stable_random_sampling_and_hourly_limit(self):
        policy = {**self.policy, "enabled": True, "mode": "random", "ratio": .5, "agent_id": AGENT,
                  "lookback_hours": 24}
        samples = [dict(trace(task_id=f"task-{i}"), trace_id=f"trace-{i}") for i in range(30)]
        expected = sorted(row["online_execution_id"] for sample in samples if
                          int(fingerprint([(row := trace_stats(sample))["online_execution_id"], "policy", 1])[:16], 16)
                          < 2**63)
        with self.center.store.connect(write=True) as db:
            db.execute("UPDATE configurations SET body=? WHERE kind='policy'", (json.dumps(policy),))
        with patch("project_b.online_service.read_traces", return_value=samples):
            self.center.sample(self.when)
            self.center.sample(self.when)
        with self.center.store.connect() as db:
            ids = [row[0] for row in db.execute("SELECT execution_id FROM evaluations ORDER BY execution_id")]
            scan = db.execute("SELECT eligible,selected,dispatched FROM sampling_scans").fetchone()
        self.assertEqual(ids, expected[:2])
        self.assertEqual(tuple(scan), (len(samples), len(expected), 2))

    def test_alert_minimum_streak_recovery_and_cooldown(self):
        _, rule = self.center.configure("rule", None, {"name": "工具告警", "metric": "tool_failure_rate", "operator": "gt",
            "threshold": .25, "filters": {"tool": "stock"}, "minimum_samples": 3, "consecutive": 2,
            "cooldown_minutes": 5, "enabled": True}, "create")
        target = (AGENT, "1", None)
        t = self.when
        for bucket, count in ((1, 2), (2, 3)):
            self.center.observation(rule, target, t + 60 * bucket, bucket, .9, count, [])
        self.assertFalse(self.center.alerts())
        self.center.observation(rule, target, t + 180, 3, .9, 3, [{"trace_id": "sample"}])
        alert = self.center.alerts()[0]
        self.center.update_alert(alert["alert_id"], "acknowledge", "ack", {})
        self.center.observation(rule, target, t + 240, 4, 1, 3, [])
        self.assertEqual(len(self.center.alerts()), 1)
        self.center.observation(rule, target, t + 300, 5, .1, 3, [])
        self.assertEqual(self.center.alert(alert["alert_id"])["status"], "recovered")
        for bucket in (6, 7):
            self.center.observation(rule, target, t + 60 * bucket, bucket, .9, 3, [])
        self.assertEqual(len(self.center.alerts()), 1)
        self.center.observation(rule, target, t + 660, 11, .9, 3, [])
        self.center.observation(rule, target, t + 720, 12, .9, 3, [])
        self.assertEqual(len(self.center.alerts()), 2)


@unittest.skipUnless(COLLECTOR and CASE_CENTER, "Requires formal Trace and Case centers")
class OnlineHTTPTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.root = Path(resources.enter_context(TemporaryDirectory()))
        key = uuid4().hex
        resources.enter_context(patch.dict("os.environ", {"PROJECT_B_TRACE_KEY_REFS":
            json.dumps({AGENT: "PROJECT_B_TEST_ONLINE_KEY"}), "PROJECT_B_TEST_ONLINE_KEY": key}))
        self.workbench_resources = resources.enter_context(ExitStack())
        self.app = self.workbench_resources.enter_context(serve(create_server(port=0, project_b_data=self.root)))
        self.mock = resources.enter_context(serve(create_mock()))
        self.port = self.app.server_port
        self.client = Client(endpoint=f"http://127.0.0.1:{self.port}", api_key=key, agent_id=AGENT, agent_version="1",
                             capture_input=True, capture_output=True, capture_error=True, flush_interval=.02)
        resources.callback(self.client.close)
        cfg = shopping_config(self.mock.server_port)
        cfg.update(agent_id=AGENT, name="SDK 购物测试")
        cfg["timeout"] = {"request_timeout_ms": 1000, "execution_timeout_ms": 2000}
        self.api("POST", "/agents", cfg, expected=201)
        self.api("POST", "/case-center/suites", {"suite_id": "online-test", "title": "购物回归",
                 "cases": [{"case_id": "shopping", "title": "购物任务", "input": {"message": "测试"}, "checks": [check()]}]},
                 expected=201)
        self.api("POST", "/case-center/suites/online-test/versions/1/publish", {})

    def restart(self):
        self.workbench_resources.close()
        self.app = self.workbench_resources.enter_context(serve(create_server(port=self.port, project_b_data=self.root)))

    def api(self, method, path, payload=None, *, expected=200, key=None):
        return api(self.port, method, path, payload, key or (uuid4().hex if payload is not None else None), expected)

    def call_agent(self, traffic, task, message, *, fail_tool=False, with_usage=True):
        client = self.client

        @client.trace("库存", "tool", metadata={"tool": "stock"})
        def stock():
            if fail_tool:
                raise TimeoutError("test inventory")
            return True

        @client.trace("购买分析", "llm", metadata={"model": "local-demo", "usage": {
            "input_tokens": 5, "output_tokens": 3, "currency": "CNY", "cost": 0.0}} if with_usage else {})
        def choose():
            return "检查购物输入"

        @client.trace("购物", "agent")
        def call(message):
            choose()
            try:
                stock()
            except TimeoutError:
                pass
            payload = json.dumps({"query": {"message": message}}).encode()
            request = Request(f"http://127.0.0.1:{self.mock.server_port}/api/chat", data=payload,
                              headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=2) as response:
                return json.load(response)["payload"]["value"]

        with client.trace_context(metadata={"traffic_source": traffic, "task_id": task, "task_type": "shopping",
                                            "environment_id": "sandbox", "task_phase": "final" if fail_tool else "step"}) as ctx:
            call(message)
        self.assertTrue(client.flush(2))
        return ctx.trace_id

    def test_monitoring_evaluation_candidate_and_patrol(self):
        one = self.call_agent("online", "task-a", "准备")
        two = self.call_agent("online", "task-a", "实际", fail_tool=True, with_usage=False)
        for source in ("offline", "patrol", "fixture", "unknown"):
            self.call_agent(source, source, source)
        monitor = self.api("GET", "/monitoring/dashboard")
        self.assertEqual(monitor["overview"]["count"], 2)
        self.assertEqual(monitor["overview"]["task_count"], 1)
        self.assertIsNone(monitor["overview"]["completion_rate"])
        self.assertEqual(monitor["overview"]["tokens"]["valid"], 1)
        self.assertEqual(monitor["tools"][0]["timeout_count"], 1)
        span = monitor["tools"][0]["trace_refs"][-1]
        self.assertEqual(span["trace_id"], two)
        self.assertEqual(self.api("GET", f"/traces/{AGENT}/{two}/spans/{span['span_id']}")["span_id"], span["span_id"])
        evaluator = {"suite_id": "online-test", "suite_version": "1", "case_id": "shopping"}
        policy = self.api("POST", "/sampling-policies", {"name": "购物超时抽样", "agent_id": AGENT,
                          "mode": "condition", "filters": {"tool": "stock"}, "enabled": True, "evaluator": evaluator}, expected=201)
        center = self.app.online
        center.sample(now_seconds())
        items = self.wait_for(lambda: self.api("GET", "/online-evaluations")["items"],
                              lambda rows: rows and all(row["status"] == "completed" for row in rows))
        center.sample(now_seconds())
        self.assertEqual(self.api("GET", "/online-evaluations")["total"], 1)
        identity = items[0]["evaluation_id"]
        detail = self.api("GET", f"/online-evaluations/{identity}")
        self.assertEqual(detail["quality"], "fail")
        self.assertEqual({ref["trace_id"] for ref in detail["trace_refs"]}, {one, two})
        self.assertEqual(detail["evaluator_version"], policy["evaluator"]["version"])
        candidate = self.api("POST", f"/online-evaluations/{identity}/case-candidate", {}, expected=201)
        self.assertEqual(candidate["case"]["case_type"], "bad")
        self.assertEqual(candidate["source"]["kind"], "online")
        self.assertEqual(candidate["status"], "pending")
        self.assertEqual(len(self.mock.requests), 6, "online research must not execute Agent again")
        plan = self.api("POST", "/patrol-plans", {"name": "购物沙箱巡检", "agent_id": AGENT, "agent_version": "1",
                        "suite_id": "online-test", "suite_version": "1", "environment_id": "sandbox",
                        "authorized": True, "enabled": True, "timeout_seconds": 10}, expected=201)
        path = "/patrol-plans/" + plan["id"]
        queued = self.api("POST", path + "/run", {}, expected=202, key="patrol")
        self.assertEqual(self.api("POST", path + "/run", {}, expected=202, key="patrol"), queued)
        center.run_patrols(now_seconds())
        job = self.wait_for(lambda: self.api("GET", path + "/executions")["items"][0],
                            lambda row: row["status"] == "completed", extra=lambda: center.run_patrols(now_seconds()))
        self.assertEqual(job["traffic_source"], "patrol")
        self.assertEqual(self.api("GET", "/runs/" + job["run_id"])["traffic_source"], "patrol")
        self.assertIsNotNone(job["report_url"])
        self.assertIsNotNone(self.api("GET", "/monitoring/alerts")["items"][0]["actual_value"])
        self.assertEqual(self.api("GET", "/monitoring/overview")["count"], 2)
        slot = plan["updated_at"] + plan["interval_minutes"] * 60 + 1
        center.run_patrols(slot)
        self.wait_for(lambda: self.api("GET", path + "/executions")["items"],
                      lambda rows: len(rows) == 2 and rows[0]["status"] == "completed",
                      extra=lambda: center.run_patrols(slot))
        center.run_patrols(slot)
        self.assertEqual(self.api("GET", path + "/executions")["total"], 2)

    def test_online_sampling_waits_for_parent_spans_and_trace_end(self):
        center = self.app.online
        client = self.client

        @client.trace("库存工具", "tool")
        def lookup():
            return True

        @client.trace("购物", "agent")
        def agent():
            lookup()
            self.assertTrue(client.flush(2))
            trace = self.api("GET", f"/traces/{AGENT}/{context.trace_id}")
            self.assertEqual(trace["collection_status"], "collecting")
            self.api("POST", "/sampling-policies", {"name": "等待在线 Trace 完成", "agent_id": AGENT,
                     "mode": "all", "enabled": True, "evaluator": {
                         "suite_id": "online-test", "suite_version": "1", "case_id": "shopping"}}, expected=201)
            center.sample(now_seconds())
            self.assertEqual(self.api("GET", "/online-evaluations")["total"], 0)
            return {"received": {"message": "实际回答"}}

        metadata = {"traffic_source": "online", "task_id": "slow-response", "task_type": "shopping"}
        with client.trace_context(metadata={**metadata, "task_phase": "step"}):
            lookup()
        with client.trace_context(metadata={**metadata, "task_phase": "final"}) as context:
            agent()
        self.assertTrue(client.flush(2))
        center.sample(now_seconds())
        rows = self.wait_for(lambda: self.api("GET", "/online-evaluations")["items"],
                             lambda items: len(items) == 1 and items[0]["status"] == "completed")
        self.assertEqual(rows[0]["evidence_status"], "complete")
        self.assertEqual(rows[0]["quality"], "fail")

    def test_verified_record_import_and_delivery_counters(self):
        record = {"agent_id": AGENT, "agent_version": "1", "record_id": "manual-order", "confirmed_real": True,
                  "outcome_verified": True, "record": {"environment_id": "sandbox", "data_kind": "online",
                  "input": {"message": "购物"}, "output": {"cart": []}, "execution": {"status": "completed"},
                  "business_state": {"task_status": "completed"}}}
        self.api("POST", "/online-executions/import/validate", record)
        self.assertEqual(self.api("GET", "/monitoring/overview")["count"], 0)
        self.api("POST", "/online-executions/import", record, expected=201)
        self.api("POST", "/online-executions/import", record)
        result = self.api("GET", "/monitoring/overview")
        self.assertEqual((result["count"], result["verifiable_tasks"], result["completion_rate"]), (1, 1, 1))
        self.assertIsNone(result["p95"]["value"])
        offline = {**record, "record": {**record["record"], "run_id": "offline"}}
        self.api("POST", "/online-executions/import", offline, expected=422)

        identity = self.call_agent("online", "delivery", "actual")
        collector = self.app.project_b.traces
        originals = collector.raw((AGENT, identity), 0, 20)["items"]
        envelope = next(row["content"] for row in originals if row["content"]["spans"])
        secret = self.app.project_b.trace_access.secrets[AGENT]

        def deliver(item):
            request = Request(f"http://127.0.0.1:{self.port}/api/v1/traces",
                              data=json.dumps({"traces": [item]}).encode(),
                              headers={"Content-Type": "application/json", "X-API-Key": secret})
            with urlopen(request, timeout=3) as response:
                return json.load(response)

        self.assertGreater(deliver(envelope)["duplicate_spans"], 0)
        conflicting = {**envelope, "spans": [dict(envelope["spans"][0], name="重投冲突")]}
        with self.assertRaises(HTTPError) as error:
            deliver(conflicting)
        self.assertEqual(error.exception.code, 409)
        self.restart()
        result = self.api("GET", "/monitoring/overview")
        self.assertEqual(result["count"], 2)
        self.assertGreater(result["duplicate_upload_records"], 0)
        self.assertEqual(result["conflicting_batches"], 1)

    @staticmethod
    def wait_for(probe, done, extra=None):
        for _ in range(150):
            if extra:
                extra()
            value = probe()
            if done(value):
                return value
            sleep(.03)
        raise AssertionError(value)
def browser_demo():
    """Exercise the real SDK and leave the local workbench open for the browser test."""
    case = OnlineHTTPTests()
    try:
        case.setUp()
        case.call_agent("online", "browser-task", "准备")
        trace_id = case.call_agent("online", "browser-task", "偏离预期", fail_tool=True)
        case.call_agent("offline", "excluded", "隔离")
        rule = case.api("POST", "/monitoring/rules", {"name": "库存工具告警", "metric": "tool_failure_rate",
                        "operator": "gt", "threshold": .25, "filters": {"tool": "stock"}, "minimum_samples": 1,
                        "window_minutes": 1, "enabled": True}, expected=201)
        case.api("POST", "/sampling-policies", {"name": "购物条件抽样", "agent_id": AGENT, "mode": "condition",
                 "filters": {"task_type": "shopping"}, "enabled": True, "evaluator": {
                     "suite_id": "online-test", "suite_version": "1", "case_id": "shopping"}}, expected=201)
        plan = case.api("POST", "/patrol-plans", {"name": "购物沙箱巡检", "agent_id": AGENT, "agent_version": "1",
                        "suite_id": "online-test", "suite_version": "1", "environment_id": "sandbox",
                        "authorized": True, "enabled": False, "timeout_seconds": 10}, expected=201)
        center = case.app.online
        center.sample(now_seconds())
        cases = case.wait_for(lambda: case.api("GET", "/online-evaluations")["items"],
                              lambda rows: rows and rows[0]["status"] == "completed")
        print(json.dumps({"url": f"http://127.0.0.1:{case.port}", "evaluation_id": cases[0]["evaluation_id"],
                          "plan_id": plan["id"], "alert_rule_id": rule["id"], "trace_id": trace_id}), flush=True)
        for line in sys.stdin:
            if line.strip() == "restart":
                case.restart()
                print("restarted", flush=True)
    finally:
        case.doCleanups()


if __name__ == "__main__":
    browser_demo()
