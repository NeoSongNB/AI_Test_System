"""Kill and restart the workbench while an isolated HTTP Trial is in flight."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest

from examples.mock_agents.configure import shopping_config
from examples.mock_agents.shopping_agent_server import create_mock
from test_project_b import request


ROOT = Path(__file__).resolve().parents[1]


class ProcessRecoveryTests(unittest.TestCase):
    def test_interrupted_external_run_preserves_completed_history(self):
        entered = Event()
        release = Event()
        agent = create_mock(port=0)
        calls = 0

        class BlockingAgent(agent.RequestHandlerClass):
            def do_POST(self):
                nonlocal calls
                calls += 1
                entered.set()
                release.wait(10)

        agent.RequestHandlerClass = BlockingAgent
        thread = Thread(target=agent.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(agent.server_close)
        self.addCleanup(agent.shutdown)
        self.addCleanup(release.set)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            process, port = self.start_app(root)
            try:
                self.api(port, "POST", "/suites", {"suite_id": "process", "title": "Process",
                    "cases": [{"case_id": "demo", "title": "Demo", "input": {"message": "确认"},
                               "checks": [{"check_id": "observed", "dimension": "result", "type": "exists",
                                           "source": "output", "required": True}]}]}, status=201)
                parameters = {"suite_id": "process", "suite_version": "1"}
                records = {**parameters, "mode": "records", "records": [
                    {"case_id": "demo", "environment_id": "test", "source_task_id": "evidence",
                     "output": {"status": "ok"}}]}
                finished = self.api(port, "POST", "/runs", records, key="process-finished", status=202)["run_id"]
                self.wait_status(port, finished, "completed")
                before = self.api(port, "GET", f"/runs/{finished}/report")
                config = shopping_config(agent.server_port)
                self.api(port, "POST", "/agents", config, key="process-agent", status=201)
                body = {**parameters, "mode": "external_http", "agent_id": config["agent_id"], "agent_config_version": "1"}
                interrupted = self.api(port, "POST", "/runs", body, key="process-interrupted", status=202)["run_id"]
                self.assertTrue(entered.wait(5))
                second = self.api(port, "POST", "/runs", body, key="process-second", status=202)["run_id"]
                self.wait_status(port, second, "running")
                queued = self.api(port, "POST", "/runs", records, key="process-queued", status=202)["run_id"]
                self.assertEqual(self.api(port, "GET", f"/runs/{queued}")["status"], "queued")
                process.kill()
                process.wait(timeout=8)
            finally:
                self.stop_app(process)
                release.set()

            restarted, port = self.start_app(root)
            try:
                self.assertEqual(self.api(port, "GET", f"/runs/{finished}/report"), before)
                self.assertEqual(self.api(port, "POST", "/runs", body, key="process-interrupted",
                                          status=202)["run_id"], interrupted)
                for claimed in (interrupted, second):
                    state = self.api(port, "GET", f"/runs/{claimed}")
                    self.assertEqual((state["status"], state["error"]["code"]), ("failed", "INTERRUPTED"))
                    self.assertIn(b"event: run.failed", self.api(port, "GET", f"/runs/{claimed}/events"))
                self.wait_status(port, queued, "completed")
                self.assertEqual(self.api(port, "POST", "/runs", records, key="process-queued",
                                          status=202)["run_id"], queued)
                self.assertEqual(self.api(port, "GET", f"/runs/{queued}/records")["records"][0]["output"],
                                 {"status": "ok"})
                self.assertIn(b"event: run.completed", self.api(port, "GET", f"/runs/{queued}/events"))
                self.assertEqual(calls, 1)
            finally:
                self.stop_app(restarted)

    def wait_status(self, port, run_id, expected):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            state = self.api(port, "GET", f"/runs/{run_id}")
            if state["status"] == expected:
                return
            self.assertNotIn(state["status"], ("completed", "failed"), state)
            sleep(.03)
        self.fail(f"Run {run_id} did not reach {expected}")

    @staticmethod
    def api(port, method, route, body=None, *, key=None, status=200):
        return request(port, method, "/api/v1" + route, body, key, status)

    def start_app(self, root):
        env = {**os.environ, "PROJECT_B_TRACE_KEY_REFS": "{}", "PROJECT_B_DATABASE_URL": ""}
        log = root / "process.log"
        with log.open("w", encoding="utf-8") as stdout:
            process = subprocess.Popen([sys.executable, str(ROOT / "examples/seven_dimensions/server.py"),
                                        "--port", "0", "--project-b-data", str(root)], cwd=ROOT,
                                       env=env, stdout=stdout, stderr=subprocess.STDOUT)
        try:
            deadline = monotonic() + 10
            while monotonic() < deadline and process.poll() is None:
                for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith("Local: http://127.0.0.1:"):
                        port = int(line.rsplit(":", 1)[1])
                        try:
                            request(port, "GET", "/health/ready")
                            return process, port
                        except OSError:
                            break
                sleep(.04)
            self.fail("隔离验收进程启动超时。")
        except BaseException:
            self.stop_app(process)
            raise

    @staticmethod
    def stop_app(process):
        if process.poll() is None:
            process.kill()
        process.wait(timeout=8)
