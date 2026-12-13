"""Bounded progress journal committed together with the local Run status."""

from datetime import datetime


TERMINAL = {"completed", "failed", "cancelled"}
EVENT_LIMIT = 128
PROJECTION = ("status", "started_at", "finished_at", "finished_cases", "total_cases", "current_case_id",
              "current_repeat_index", "current_external_task_id", "progress", "report_url", "error",
              "cancel_requested_at")


def cancel(status, finished_at):
    status.update(status="cancelled", finished_at=finished_at, current_case_id=None,
                  current_repeat_index=None, report_url=None, error=None)
    if "current_external_task_id" in status:
        status["current_external_task_id"] = None
    progress(status)
    event(status, "run.cancelled")


def progress(status, phase=None, *, failed_trial=False):
    failed = status.get("progress", {}).get("failed", 0) + int(failed_trial)
    completed = status["finished_cases"]
    active = int(phase is not None)
    status["progress"] = {
        "total": status["total_cases"],
        "queued": max(0, status["total_cases"] - completed - active) if status["status"] not in TERMINAL else 0,
        "executing": int(phase == "executing"),
        "evaluating": int(phase == "evaluating"),
        "completed": completed - failed,
        "failed": failed,
    }


def event(status, event_type, trial_id=None, *, case_id=None, repeat_index=None):
    journal = status.get("_events", [])
    cursor = journal[-1]["event_id"] + 1 if journal else 1
    row = {"event_id": cursor, "run_id": status["run_id"], "trial_id": trial_id, "type": event_type,
           "data": {key: status[key] for key in PROJECTION if key in status}}
    if case_id is not None:
        row.update(case_id=case_id, repeat_index=repeat_index)
    status["_events"] = [*journal[-(EVENT_LIMIT - 1):], row]


def public_status(status):
    public = {key: value for key, value in status.items() if key != "_events"}
    events = status.get("_events", [])
    public["event_cursor"] = events[-1]["event_id"] if events else 0
    started, finished = status.get("started_at"), status.get("finished_at")
    if started and "progress" in public:
        start = datetime.fromisoformat(started)
        end = datetime.fromisoformat(finished) if finished else datetime.now(start.tzinfo)
        public["progress"] = {**public["progress"], "elapsed_ms": max(0, round((end - start).total_seconds() * 1000))}
    return public


def events_since(status, after):
    journal = status.get("_events", [])
    oldest = journal[0]["event_id"] if journal else 1
    latest = journal[-1]["event_id"] if journal else 0
    if after < oldest - 1 or after > latest or (not journal and after == 0):
        return [{"event_id": latest, "run_id": status["run_id"], "trial_id": None, "type": "progress.reset",
                 "data": public_status(status)}]
    return [row for row in journal if row["event_id"] > after]
