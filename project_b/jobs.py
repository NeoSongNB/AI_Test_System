"""Small, durable local Run queue and separate execution / evaluation workers.

The Run directory is the job: status.json is the authoritative state and
job.json identifies jobs atomically committed with their frozen input.
A single server owns the data directory; the caller serializes claims.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Thread

from .run_progress import event
from .store import is_run_id, now, read_json, write_json

MAX_PENDING = 64
DISPATCHERS = 2


class RunQueue:
    def __init__(self, root):
        self.root = root

    def pending(self):
        jobs = []
        for directory in self.root.iterdir():
            if not is_run_id(directory.name) or not (directory / "job.json").is_file():
                continue
            status = read_json(directory / "status.json")
            if status["status"] == "queued" and status["started_at"] is None:
                jobs.append((directory, status))
        return sorted(jobs, key=lambda row: (row[1]["created_at"], row[0].name))

    def claim(self):
        pending = self.pending()
        if not pending:
            return None
        directory, status = pending[0]
        # Persist the claim BEFORE any external request. A claimed job is
        # never replayed automatically after an interruption.
        status.update(status="running", started_at=now())
        event(status, "run.started")
        write_json(directory / "status.json", status)
        return directory, status


class StageWorkers:
    def __init__(self):
        self.execution = ThreadPoolExecutor(max_workers=1, thread_name_prefix="project-b-execution")
        self.evaluation = ThreadPoolExecutor(max_workers=1, thread_name_prefix="project-b-evaluation")
        self.dispatchers = []

    def start(self, target):
        for index in range(DISPATCHERS):
            worker = Thread(target=target, daemon=True, name=f"project-b-dispatch-{index + 1}")
            worker.start()
            self.dispatchers.append(worker)

    def close(self):
        for worker in self.dispatchers:
            worker.join()
        self.execution.shutdown(wait=True)
        self.evaluation.shutdown(wait=True)
