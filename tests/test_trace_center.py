"""Protocol, persistence and real SDK execution against the workbench Collector."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from examples.mock_agents.trace_agent_server import create_demo, demo_config, demo_suite
from examples.seven_dimensions.server import create_server


KEYS = {"trace-demo-sync": uuid4().hex, "trace-demo-async": uuid4().hex}
WHEN = "2026-12-07T00:00:00.000Z"
END = "2026-12-07T00:00:01.000Z"


def span(identity, parent=None, **fields):
    return {"span_id": identity, "parent_span_id": parent, "name": identity, "type": "custom",
            "start_time": WHEN, "end_time": END, "duration_ms": 1000, "status": "ok", **fields}


def envelope(identity, spans=(), count=None, **fields):
    item = {"schema_version": "1", "agent_id": "trace-demo-sync", "trace_id": identity, "spans": list(spans), **fields}
    if count is not None:
        item["end"] = {"status": "ok", "end_time": END, "expected_span_count": count}
    return item


class TraceCenterTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        refs = {agent: "TRACE_TEST_" + str(i) for i, agent in enumerate(KEYS)}
        self.env = patch.dict("os.environ", {"PROJECT_B_TRACE_KEY_REFS": json.dumps(refs),
                                           **{refs[agent]: secret for agent, secret in KEYS.items()}})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.app = self.serve(create_server(port=0, project_b_data=self.data))
        self.base = f"http://127.0.0.1:{self.app[0].server_port}"
        active = {mode: ("trace-demo-" + mode, KEYS["trace-demo-" + mode]) for mode in ("sync", "async")}
        self.agent = self.serve(create_demo(self.base, active))[0]
        for mode, (agent, _) in active.items():
            self.api("/agents", demo_config(self.agent.server_port, mode, agent), status=201)
        self.api("/suites", demo_suite(), status=201)

    def serve(self, server):
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(self.stop, server, worker)
        return server, worker

    @staticmethod
    def stop(server, worker):
        if worker.is_alive():
            server.shutdown()
            worker.join(2)
            server.server_close()

    def call(self, path, payload=None, key=None, status=200, content_type="application/json", headers=None):
        header = {"Content-Type": content_type, "Idempotency-Key": uuid4().hex, **(headers or {})}
        if key is not None:
            header["X-API-Key"] = key
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode()
        try:
            response = urlopen(Request(self.base + path, data=payload, headers=header), timeout=10)
        except HTTPError as error:
            response = error
        with response:
            text = response.read().decode()
            self.assertEqual(response.status, status, text[:350])
            return json.loads(text) if response.headers.get_content_type() == "application/json" else text

    def api(self, path, payload=None, **params):
        return self.call("/api/v1" + path, payload, **params)

    def send(self, *items, status=200, key=KEYS["trace-demo-sync"]):
        return self.api("/traces", {"traces": list(items)}, status=status, key=key)

    def trace(self, identity, agent="trace-demo-sync"):
        return self.api(f"/traces/{agent}/{identity}")

    def wait(self, run):
        limit = monotonic() + 9
        while monotonic() < limit:
            state = self.api("/runs/" + run)
            if state["status"] in ("completed", "failed"):
                self.assertEqual(state["status"], "completed", state)
                return self.api(f"/runs/{run}/report")
            sleep(0.025)
        self.fail("run did not become terminal")

    def run_mode(self, mode, **kwargs):
        payload = {"agent_id": "trace-demo-" + mode, "agent_config_version": "1", "mode": "external_http",
                   "suite_id": "trace-demo", "suite_version": "1", "judge_profile": "off", **kwargs}
        return self.api("/runs", payload, status=202)["run_id"]

    def test_end_before_child_and_parent_with_exact_replays(self):
        end = envelope("ordered", count=2)
        child = envelope("ordered", [span("child", "root")])
        parent = envelope("ordered", [span("root")])
        self.assertEqual(self.send(end)["accepted_ends"], 1)
        self.assertEqual(self.send(end)["duplicate_ends"], 1)
        self.assertEqual(self.trace("ordered")["collection_status"], "partial")
        self.send(child)
        self.assertEqual(self.trace("ordered")["issues"], {"child": "missing_parent"})
        self.send(parent)
        self.assertEqual(self.trace("ordered")["collection_status"], "complete")
        self.assertEqual(self.send(child)["duplicate_spans"], 1)
        self.assertEqual(self.api("/traces/trace-demo-sync/ordered/raw")["total"], 3)

    def test_span_detail_requires_source_when_ids_collide(self):
        trace_id = "colliding-span-sources"
        self.send(envelope(trace_id, [span("shared")]))
        store = self.app[0].project_b.traces
        with store.connect(write=True) as db:
            store.put_span(db, ("trace-demo-sync", trace_id), "http",
                           {"span_id": "shared", "name": "legacy evidence", "type": "custom"}, "test-http")
        path = f"/traces/trace-demo-sync/{trace_id}/spans/shared"
        self.assertEqual(self.api(path, status=409)["error"]["code"], "AMBIGUOUS_SPAN")
        self.assertEqual(self.api(path + "?span_source=http")["name"], "legacy evidence")
        self.assertEqual(self.api(path + "?span_source=sdk")["name"], "shared")
        self.api(path + "?span_source=import", status=404)

    def test_conflict_batch_rolls_back_and_cannot_exceed_end(self):
        root = envelope("bounded", [span("root")], count=1)
        self.send(root)
        original = self.trace("bounded")
        for item in (
            envelope("bounded", [span("root", name="new title")]),
            envelope("bounded", [span("extra")]),
            envelope("bounded", count=2),
            envelope("bounded", [span("root")], metadata={"new": True}),
        ):
            with self.subTest(item=item):
                error = self.send(envelope("would-be-partial", count=0), item, status=409)
                self.assertEqual(error["error"]["code"], "TRACE_CONFLICT")
                self.api("/traces/trace-demo-sync/would-be-partial", status=404)
                self.assertEqual(self.trace("bounded"), original)

    def test_cycle_missing_empty_online_scope_and_agent_isolation(self):
        self.send(envelope("cycle", [span("a", "b"), span("b", "a")], count=2),
                  envelope("gap", [span("a", "absent"), span("b", "a")], count=2),
                  envelope("empty", count=0), envelope("collecting", [span("a")]))
        self.assertEqual(self.trace("cycle")["issues"], {"a": "cycle", "b": "cycle"})
        self.assertEqual(self.trace("gap")["issues"], {"a": "missing_parent", "b": "unreachable"})
        self.assertEqual(self.trace("empty")["collection_status"], "empty")
        self.assertEqual(self.trace("collecting")["collection_status"], "collecting")
        self.assertEqual(self.send(envelope("empty", agent_id="trace-demo-async", count=0),
                                   key=KEYS["trace-demo-async"])["accepted_ends"], 1)
        self.assertEqual(self.send(envelope("empty", run_id=None, trial_id=None, count=0))["duplicate_ends"], 1)
        self.assertEqual(self.send(envelope("bad", agent_id="trace-demo-async", count=0), status=401)["error"]["code"],
                         "UNAUTHORIZED")
        self.assertEqual(self.send(envelope("bad", run_id="run", trial_id="trial", count=0), status=409)["error"]["code"],
                         "TRACE_CONFLICT")

    def test_auth_validation_and_size_limits(self):
        self.api("/traces", {"traces": []}, status=401)
        key = KEYS["trace-demo-sync"]
        bad_requests = [
            b'{"traces":[],"traces":[]}', b'{"numbers":1e1000}',
            {"traces": [envelope("malformed", [span("x", "x")])]},
            {"traces": [envelope("too-many", [span(str(i)) for i in range(128)], count=128)]},
            {"traces": [envelope("big-field", [span("id", output="x" * 13000)])]},
            {"traces": [envelope("deep", [span("id", output=[[[[[[[[[[[[[[0]]]]]]]]]]]]]])])]},
        ]
        for body in bad_requests:
            self.assertEqual(self.api("/traces", body, key=key, status=400)["error"]["code"], "INVALID_REQUEST")
        self.assertEqual(self.api("/traces", b"x" * (256 * 1024 + 1), key=key, status=413)["error"]["code"],
                         "REQUEST_TOO_LARGE")
        self.api("/traces", b"{}", key=key, content_type="text/plain", status=415)
        self.api("/traces", headers={"Origin": "https://example.test"}, status=403)

    def test_query_and_persistence_after_restart(self):
        secret = KEYS["trace-demo-sync"]
        self.send(envelope("live", [span("lookup", type="retrieval", output={
            "Authorization": "another-local-secret", "password": "local-password",
            "note": "Authorization: Bearer hidden-value " + secret, "safe": 42}, metadata={"model_name": "offline-model"})],
                           count=1, agent_version="v2"))
        response = self.api("/traces?agent_version=v2&source=sdk&q=lookup&span_type=retrieval&limit=1&sort=duration")
        self.assertEqual(response["total"], 1)
        self.assertNotIn("spans", response["items"][0])
        self.assertEqual(self.api("/traces/summary?source=sdk")["complete_rate"], 1.0)
        before = self.trace("live")
        self.stop(*self.app)
        self.app = self.serve(create_server(port=0, project_b_data=self.data))
        self.base = f"http://127.0.0.1:{self.app[0].server_port}"
        self.assertEqual(self.trace("live"), before)
        exported = json.dumps(self.api("/traces/trace-demo-sync/live/export"))
        for value in (secret, "another-local-secret", "local-password", "hidden-value"):
            self.assertNotIn(value, exported)
        self.assertIn("REDACTED", exported)
        self.assertEqual(self.api("/traces/trace-demo-sync/live/spans/lookup")["model_name"], "offline-model")

    def test_import_preview_legacy_v1_and_execution_record(self):
        legacy = [{"id": "event1", "seq": 1, "type": "tool", "data": {"password": "plaintext"}}]
        bad = self.api("/traces/import/validate", {"document": [{**legacy[0], "seq": "invalid"}]}, status=422)
        self.assertEqual(bad["error"]["details"]["path"], "trace[0]")
        for document in (legacy, {"trace": legacy, "run_id": "claimed"}, envelope("old", [span("one")], count=1)):
            payload = {"agent_id": "archive", "document": document}
            preview = self.api("/traces/import/validate", payload)["items"][0]
            identity = preview["trace"]["trace_id"]
            self.api("/traces/archive/" + identity, status=404)
            self.api("/traces/import", payload, status=201)
            self.assertTrue(self.api("/traces/import", payload)["items"][0]["duplicate"])
            actual = self.trace(identity, "archive")
            self.assertEqual(actual["sources"], ["import"])
            self.assertIsNone(actual["run_id"])
            self.assertEqual(actual["collection_status"], "complete")
            spans = self.api(f"/traces/archive/{identity}/spans")["items"]
            self.assertEqual("start_time" in spans[0], isinstance(document, dict) and "spans" in document)
        self.assertEqual(self.api("/traces?source=import&limit=1")["total"], 3)
        self.assertEqual(self.api("/traces?source=import&limit=1&offset=1")["offset"], 1)

    def test_real_http_sdk_sync_async_repeats_and_report_references(self):
        multi = demo_suite()
        multi.update(suite_id="trace-multi")
        multi["cases"][0]["turns"] = [{"message": "one"}, {"message": "two"}]
        multi["cases"].append({**deepcopy(multi["cases"][0]), "case_id": "second"})
        self.api("/suites", multi, status=201)
        sync = self.wait(self.run_mode("sync", repeat_count=2, suite_id="trace-multi"))
        async_report = self.wait(self.run_mode("async"))
        for report in (sync, async_report):
            ids, trials = set(), set()
            for row in report["cases"]:
                self.assertNotIn(row["trial_id"], trials)
                trials.add(row["trial_id"])
                self.assertEqual(len(row["trace_refs"]), len(row["turns"]))
                self.assertEqual(row["trace_collection_status"], "complete")
                self.assertTrue(row["observation"]["trace"])
                self.assertEqual({check["check_id"]: check["status"] for check in row["checks"]},
                                 {"evidence-sdk": "fail", "outcome": "pass"})
                for ref in row["trace_refs"]:
                    detail = self.trace(ref["trace_id"], ref["agent_id"])
                    self.assertNotIn(detail["trace_id"], ids)
                    ids.add(detail["trace_id"])
                    self.assertEqual(detail["trial_id"], row["trial_id"])
                    self.assertEqual(detail["run_id"], report["run_id"])
                    self.assertEqual(detail["sources"], ["sdk", "http"])
                    self.assertEqual(detail["token_usage"], 7)
                explanation = self.api(f"/runs/{report['run_id']}/cases/{row['case_id']}/explanation"
                                       f"?repeat_index={row['repeat_index']}")
                check = explanation["attempts"][0]["checks"][0]
                ref = check["evidence"][0]["span_ref"]
                path = f"/traces/{ref['agent_id']}/{ref['trace_id']}/spans/{ref['span_id']}"
                detail = self.api(path + "?snapshot_id=" + ref["snapshot_id"])
                self.assertEqual(detail["name"], row["trace_spans"][0]["name"])
                self.assertEqual(ref["field_path"], "name")
            html = self.call("/api/v1/runs/" + report["run_id"] + "/report?format=html")
            self.assertIn("定位 Span", html)
        row = sync["cases"][0]
        ref = row["trace_refs"][0]
        path = "/case-center/candidates"
        mining = {"source": "offline", "run_id": sync["run_id"], "case_id": row["case_id"],
                  "repeat_index": row["repeat_index"], "trace_id": ref["trace_id"]}
        mined = self.api(path, mining, status=201)
        self.assertEqual(mined["source"]["trial_id"], row["trial_id"])
        self.assertEqual(mined["source"]["trace_ids"], [item["trace_id"] for item in row["trace_refs"]])
        self.assertEqual(mined["source"]["trace_id"], ref["trace_id"])
        self.assertEqual(mined["evidence"]["trace_refs"], row["trace_refs"])
        self.assertEqual(mined["evidence"]["trace_snapshot_id"], row["trace_snapshot_id"])
        self.assertEqual(self.api(path, mining)["id"], mined["id"])
        self.api(path, {**mining, "trace_id": sync["cases"][-1]["trace_refs"][0]["trace_id"]}, status=422)
        exported = self.api(f"/traces/{ref['agent_id']}/{ref['trace_id']}/export?snapshot_id={row['trace_snapshot_id']}")
        payload = {"document": exported, "agent_id": ref["agent_id"], "run_id": sync["run_id"], "trial_id": row["trial_id"]}
        imported = self.api("/traces/import", payload, status=201)["items"][0]["trace"]
        self.assertEqual(imported["sources"], ["import"])
        self.assertEqual(imported["trial_id"], row["trial_id"])
        self.assertEqual(imported["span_count"], 5)
        trial = f"/runs/{sync['run_id']}/trials/{row['trial_id']}/traces"
        self.assertIn(imported["trace_id"], {trace["trace_id"] for trace in self.api(trial)["items"]})
        new = self.api(trial + "/snapshot", {}, status=201)["snapshot_id"]
        self.api(f"/traces/{ref['agent_id']}/{imported['trace_id']}?snapshot_id={new}", status=404)
        self.assertEqual(len(self.agent.capture_headers), 9)

    def test_sdk_failure_then_late_data_and_explicit_rescore(self):
        from project_b.trace_protocol import collector_error

        service = self.app[0].project_b.trace_access
        with patch.object(service, "authenticate",
                          side_effect=collector_error(401, "UNAUTHORIZED", "Test credential rejected.")):
            run = self.run_mode("sync")
            report = self.wait(run)
        self.assertEqual(report["cases"][0]["execution"]["status"], "completed")
        self.assertEqual({check["check_id"]: check["status"] for check in report["cases"][0]["checks"]},
                         {"evidence-sdk": "unknown", "outcome": "pass"})
        row = report["cases"][0]
        trace = row["trace_refs"][0]["trace_id"]
        self.send(envelope(trace, [span("late", name="late-node")], count=1,
                           run_id=run, trial_id=row["trial_id"]))
        self.assertEqual(self.trace(trace)["collection_status"], "complete")
        self.assertEqual(self.api(f"/runs/{run}/report"), report)
        snap = self.api(f"/runs/{run}/trials/{row['trial_id']}/traces/snapshot", {}, status=201)
        rescore = self.api(f"/runs/{run}/rescore", {"trace_snapshots": {row["trial_id"]: snap["snapshot_id"]}},
                           status=202)["run_id"]
        result = self.wait(rescore)["cases"][0]
        self.assertEqual(result["trace_spans"][0]["name"], "late-node")
        self.assertEqual(result["trace_snapshot_id"], snap["snapshot_id"])
        self.assertEqual(self.api(f"/runs/{run}/report"), report)


if __name__ == "__main__":
    unittest.main()
