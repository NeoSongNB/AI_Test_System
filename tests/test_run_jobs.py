"""Durable local job-queue tests without any paid model or external Agent."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from project_b.jobs import RunQueue, StageWorkers
from project_b.store import create_run, read_json, recover_runs


class RunJobTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.queue = RunQueue(self.root)

    def make_job(self, identity, timestamp, *, durable=True):
        run_id = f"{identity:032x}"
        status = {"run_id": run_id, "status": "queued", "created_at": timestamp,
                  "started_at": None, "finished_at": None, "total_cases": 1,
                  "finished_cases": 0}
        request = {"idempotency_key": run_id, "receipt": {"body": {"run_id": run_id}}}
        directory = create_run(self.root, run_id, request, [], status, raw=[], suite={},
                               job={"version": 1, "execution_plan": None} if durable else None)
        return directory

    def test_fifo_and_restart_safety(self):
        first = self.make_job(1, "2026-12-10T01:00:00+00:00")
        queued = self.make_job(2, "2026-12-10T02:00:00+00:00")
        old = self.make_job(3, "2026-12-10T00:00:00+00:00", durable=False)
        directory, status = self.queue.claim()
        self.assertEqual(directory, first)
        self.assertEqual(status["status"], "running")
        # After a crash, the already-claimed Run may have caused a side effect.
        # It cannot be replayed; the still-queued Run has never called an Agent.
        receipts = recover_runs(self.root)
        self.assertEqual(set(receipts), {first.name, queued.name, old.name})
        for interrupted in (first, old):
            state = read_json(interrupted / "status.json")
            self.assertEqual(state["status"], "failed")
            self.assertEqual(state["error"]["code"], "INTERRUPTED")
        self.assertEqual(self.queue.claim()[0], queued)
        self.assertIsNone(self.queue.claim())

    def test_stage_workers_have_independent_threads(self):
        workers = StageWorkers()
        self.addCleanup(workers.close)
        executing = threading.Event()
        release = threading.Event()

        def execution():
            executing.set()
            self.assertTrue(release.wait(2))
            return threading.current_thread().name

        running = workers.execution.submit(execution)
        try:
            self.assertTrue(executing.wait(2))
            scored = workers.evaluation.submit(lambda: threading.current_thread().name)
            self.assertTrue(scored.result(timeout=2).startswith("project-b-evaluation"))
        finally:
            release.set()
        self.assertTrue(running.result(timeout=2).startswith("project-b-execution"))


if __name__ == "__main__":
    unittest.main()
