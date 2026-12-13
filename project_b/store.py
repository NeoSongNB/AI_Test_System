
"""File persistence for a single local server process."""

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4

from .run_progress import cancel, event, progress


class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.body = {"error": {"code": code, "message": message, "details": details or {}}}


def invalid(message):
    return ApiError(422, "INVALID_REQUEST", message)


def missing(resource):
    return ApiError(404, "NOT_FOUND", f"{resource}不存在。")


def conflict(code, message, details=None):
    return ApiError(409, code, message, details)


def fields(payload, required, optional=()):
    if not isinstance(payload, dict) or set(required) - payload.keys() or payload.keys() - set(required) - set(optional):
        raise invalid("请求字段缺失或包含不支持的字段。")


def fingerprint(payload):
    try:
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise invalid("请求包含不支持的 JSON 数值或结构。") from exc
    return hashlib.sha256(canonical).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def lock_directory(root):
    """Keep the OS lock for the lifetime of the server, including after a crash."""
    stream = (root / ".writer.lock").open("a+b")
    try:
        if os.name == "nt":
            from msvcrt import LK_NBLCK, locking

            stream.seek(0)
            locking(stream.fileno(), LK_NBLCK, 1)
        else:
            from fcntl import LOCK_EX, LOCK_NB, flock

            flock(stream.fileno(), LOCK_EX | LOCK_NB)
    except OSError as exc:
        stream.close()
        raise RuntimeError("项目 B 数据目录已由另一个进程使用，或当前无法加锁。") from exc
    return stream


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sqlite_json_text(column, *path):
    return f"CAST(json_extract({column}, '$.{'.'.join(path)}') AS TEXT)"


def sqlite_json_kind(column, *path):
    return f"json_type({column}, '$.{'.'.join(path)}')"


def atomic_write(path, content):
    with NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w",
                            newline="\n", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temporary, path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def write_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def is_run_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def run_dir(root, run_id):
    if not is_run_id(run_id) or not (root / run_id / "status.json").is_file():
        raise missing("运行")
    return root / run_id


def recover_runs(root):
    receipts = {}
    for directory in root.iterdir():
        status_path = directory / "status.json"
        if not is_run_id(directory.name) or not status_path.is_file():
            continue
        status = read_json(status_path)
        # New durable jobs not claimed yet have no possible external side
        # effects and may safely be picked up by the dispatcher after restart.
        queued_job = (status["status"] == "queued" and status.get("started_at") is None
                      and (directory / "job.json").is_file())
        if status["status"] == "running" and status.get("cancel_requested_at"):
            status["finished_cases"] = len(list((directory / "cases").glob("*.json")))
            cancel(status, now())
            write_json(status_path, status)
        elif status["status"] in {"queued", "running"} and not queued_job:
            if "current_external_task_id" in status:
                status["current_external_task_id"] = None
            status.update(
                status="failed", current_case_id=None, current_repeat_index=None, finished_at=now(),
                finished_cases=len(list((directory / "cases").glob("*.json"))),
                error={"code": "INTERRUPTED", "message": "上次运行因服务重启中断。"},
            )
            if "progress" in status:
                progress(status)
            event(status, "run.failed")
            write_json(status_path, status)
        request = read_json(directory / "request.json")
        receipts[request["idempotency_key"]] = request["receipt"]
    return receipts


def create_run(root, run_id, request, records, status, *, suite, raw, job=None):
    target = root / run_id
    with TemporaryDirectory(dir=root, prefix=".new-run-") as staging:
        directory = Path(staging) / run_id
        directory.mkdir()
        (directory / "cases").mkdir()
        write_json(directory / "request.json", request)
        write_json(directory / "records.json", records)
        write_json(directory / "source-records.json", raw)
        write_json(directory / "suite.json", suite)
        if job is not None:
            write_json(directory / "job.json", job)
        write_json(directory / "status.json", status)
        directory.rename(target)
    return target
