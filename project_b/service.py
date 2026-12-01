
"""Application service for suite runs, rule versions, and activation."""

import hashlib
import json
import logging
import threading
from pathlib import Path
from uuid import uuid4

from .checks import EVALUATOR_VERSION, check_spec, evaluate
from .data import identifier, normalize_suite, validate_records
from .judge import Judge
from .regression import compare
from .reports import build_report, render_report
from .store import ApiError, atomic_write, conflict, create_run, invalid, is_run_id, lock_directory, missing, now
from .store import read_json, recover_runs, run_dir, write_json


LOGGER = logging.getLogger(__name__)
RUN_STATES = ("queued", "running", "completed", "failed")
RULE_STATES = ("candidate", "active", "archived")
RECORD_MODE = "records"
RUN_MODES = (RECORD_MODE, "live", "offline", "mock")


def fields(payload, required, optional=()):
    if not isinstance(payload, dict) or set(required) - payload.keys() or payload.keys() - set(required) - set(optional):
        raise invalid("请求字段缺失或包含不支持的字段。")


def fingerprint(payload):
    try:
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise invalid("请求包含不支持的 JSON 数值或结构。") from exc
    return hashlib.sha256(canonical).hexdigest()


def replay(receipt, digest):
    if receipt["digest"] != digest:
        raise conflict("IDEMPOTENCY_CONFLICT", "该 Idempotency-Key 已用于不同的请求。")
    return receipt["status"], receipt["body"]


def paginate(items, offset, limit):
    return {"items": items[offset:offset + limit], "total": len(items), "offset": offset, "limit": limit}


class Backend:
    def __init__(self, root, execution_slot):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.directory_lock = lock_directory(root)
        self.slot = execution_slot
        self.lock = threading.RLock()
        self.current_run = None
        self.worker = None
        self.closed = False
        try:
            self.initialize(root)
        except Exception:
            self.directory_lock.close()
            raise

    def initialize(self, root):
        self.runs = root / "runs"
        self.rules = root / "rules"
        self.suite_directory = root / "suites"
        self.runs.mkdir(exist_ok=True)
        self.rules.mkdir(exist_ok=True)
        self.suite_directory.mkdir(exist_ok=True)
        self.suites = {}
        for path in sorted(self.suite_directory.glob("suite-*.json")):
            suite = normalize_suite(read_json(path))
            self.suites[suite["suite_id"], suite["suite_version"]] = suite
            self.ensure_rule_set(suite["workflow"])
        self.receipts = recover_runs(self.runs)

    @property
    def workflows(self):
        return sorted({suite["workflow"] for suite in self.suites.values()})

    def ensure_rule_set(self, workflow):
        path = self.rules / f"{workflow}.json"
        if not path.exists():
            version_id = f"{workflow}-v1"
            root_version = {"id": version_id, "workflow": workflow, "parent_id": None,
                            "status": "active", "source": None, "rules": [],
                            "created_at": now(), "validation_run_id": None}
            write_json(path, {"active_id": version_id, "versions": {version_id: root_version}, "receipts": {}})

    def register_suite(self, payload):
        suite = normalize_suite(payload)
        identity = suite["suite_id"], suite["suite_version"]
        with self.lock:
            self.ensure_open()
            existing = self.suites.get(identity)
            if existing and existing != suite:
                raise conflict("SUITE_VERSION_EXISTS", "此套题版本已经存在。修改用例后请使用新版本号。")
            if not existing:
                self.ensure_rule_set(suite["workflow"])
                write_json(self.suite_directory / f"suite-{identity[0]}.{identity[1]}.json", payload)
                self.suites[identity] = suite
        keys = ("suite_id", "suite_version", "workflow", "title")
        return (200 if existing else 201), {key: suite[key] for key in keys}

    def close(self):
        with self.lock:
            self.closed = True
            worker = self.worker
        if worker is not None:
            worker.join()
        self.directory_lock.close()

    def ensure_open(self):
        if self.closed:
            raise ApiError(503, "SERVER_STOPPING", "服务正在停止。")

    def suite(self, suite_id, version):
        if not isinstance(suite_id, str) or not isinstance(version, str):
            raise invalid("suite_id 与 suite_version 必须为字符串。")
        suite = self.suites.get((suite_id, version))
        if suite is None:
            raise missing("套题版本")
        return suite

    def list_suites(self, workflow, offset, limit):
        items = [{**{key: suite[key] for key in ("suite_id", "suite_version", "workflow", "title")},
                  "case_count": len(suite["cases"])}
                 for suite in self.suites.values() if workflow is None or suite["workflow"] == workflow]
        return paginate(items, offset, limit)

    def list_cases(self, suite_id, version, offset, limit):
        suite = self.suite(suite_id, version)
        items = [{key: case[key] for key in ("case_id", "title", "input", "input_ref")} for case in suite["cases"]]
        return paginate(items, offset, limit)

    def case_spec(self, suite_id, version, case_id):
        suite = self.suite(suite_id, version)
        case = next((row for row in suite["cases"] if row["case_id"] == case_id), None)
        if case is None:
            raise missing("用例")
        checks = [check_spec(key) for key in case["checks"]]
        for check in checks:
            if check["check_id"] == "online_judgment":
                check["criterion"] = case["expected"]["rubric"]
        return {"case_id": case_id, "expected": case["expected"],
                "checks": checks, "guard_for": case["guard_for"]}

    def rule_set(self, workflow):
        if workflow not in self.workflows:
            raise invalid("未知的规则作用域。")
        return read_json(self.rules / f"{workflow}.json")

    def rule_version(self, version_id, workflow=None):
        if not isinstance(version_id, str):
            raise invalid("rule_version_id 必须为字符串。")
        if version_id == "active":
            rule_set = self.rule_set(workflow)
            return rule_set["versions"][rule_set["active_id"]]
        for scope in (workflow,) if workflow else self.workflows:
            version = self.rule_set(scope)["versions"].get(version_id)
            if version is not None:
                return version
        raise missing("规则版本")

    def list_rules(self, workflow, status, offset, limit):
        versions = reversed(list(self.rule_set(workflow)["versions"].values()))
        fields = ("id", "workflow", "parent_id", "status", "source", "validation_run_id", "created_at")
        return paginate([{key: version[key] for key in fields} for version in versions
                         if status is None or version["status"] == status], offset, limit)

    def start(self, payload, key):
        digest = fingerprint(payload)
        with self.lock:
            self.ensure_open()
            if key in self.receipts:
                return replay(self.receipts[key], digest)
            fields(payload, ("suite_id", "suite_version", "rule_version_id", "records"), ("mode", "judge_profile"))
            if payload.get("mode", RECORD_MODE) != RECORD_MODE:
                raise invalid("新建运行的 mode 须为 records。")
            judge_profile = payload.get("judge_profile", "off")
            if judge_profile not in ("off", "llm"):
                raise invalid("judge_profile 须为 off 或 llm。")
            suite = self.suite(payload["suite_id"], payload["suite_version"])
            workflow = suite["workflow"]
            version = self.rule_version(payload["rule_version_id"], workflow)
            if payload["rule_version_id"] != version["id"]:
                raise invalid("提交运行时须固定实际规则版本 ID。")
            records = validate_records(suite, version, payload["records"])
            judge = None
            if judge_profile == "llm" and any("online_judgment" in case["checks"] for case in suite["cases"]):
                judge = Judge.from_env()
                if not judge:
                    raise ApiError(503, "JUDGE_NOT_CONFIGURED", "请先配置 LLM 裁判端点和密钥。")

            if not self.slot.acquire(blocking=False):
                raise conflict("RUN_BUSY", "已有评测正在执行。", {"active_run_id": self.current_run})
            run_id = uuid4().hex
            receipt = {"digest": digest, "status": 202,
                       "body": {"run_id": run_id, "status_url": f"/api/v1/runs/{run_id}"}}
            status = {
                "run_id": run_id, "status": "queued", "suite_id": suite["suite_id"],
                "suite_version": suite["suite_version"], "workflow": workflow, "mode": RECORD_MODE,
                "rule_version_id": version["id"], "environment_id": records[0]["environment_id"],
                "evaluator_version": EVALUATOR_VERSION, "judge_profile": judge.profile_id() if judge else "off",
                "finished_cases": 0, "total_cases": len(records), "current_case_id": None,
                "created_at": now(), "finished_at": None,
                "error": None, "report_url": None,
            }
            request = {"idempotency_key": key, "receipt": receipt,
                       "parameters": {field: payload[field] for field in payload if field != "records"}}
            try:
                directory = create_run(self.runs, run_id, request, records, status)
            except Exception:
                self.slot.release()
                raise
            self.receipts[key] = receipt
            self.current_run = run_id
            try:
                worker = threading.Thread(target=self.work, args=(directory, status, suite, records, judge), daemon=True)
                worker.start()
                self.worker = worker
            except RuntimeError:
                self.current_run = None
                self.slot.release()
                self.fail_run(directory / "status.json", status, "WORKER_START_FAILED")
            return receipt["status"], receipt["body"]

    @staticmethod
    def fail_run(path, status, code):
        status.update(status="failed", current_case_id=None, finished_at=now(),
                      error={"code": code, "message": "评测未能完成。"}, report_url=None)
        write_json(path, status)

    def work(self, directory, status, suite, records, judge):
        path = directory / "status.json"
        try:
            status["status"] = "running"
            rows = []
            for case, record in zip(suite["cases"], records):
                status["current_case_id"] = case["case_id"]
                with self.lock:
                    write_json(path, status)
                judgments = {}
                if judge and "online_judgment" in case["checks"]:
                    judgments["online_judgment"] = judge.evaluate(case, record)
                result = evaluate(case, record, judgments)
                with self.lock:
                    write_json(directory / "cases" / f"{case['case_id']}.json", result)
                rows.append(result)
                status["finished_cases"] = len(rows)
            final_status = {**status, "status": "completed", "current_case_id": None, "finished_at": now(),
                            "report_url": f"/api/v1/runs/{status['run_id']}/report"}
            report = build_report(final_status, rows)
            write_json(directory / "report.json", report)
            atomic_write(directory / "report.html", render_report(report))
            # Do not expose a completed run before the execution slot is ready for its successor.
            with self.lock:
                write_json(path, final_status)
                self.current_run = None
                self.slot.release()
        except Exception:
            LOGGER.error("Evaluation failed for run %s", status["run_id"])
            with self.lock:
                try:
                    self.fail_run(path, status, "RUN_FAILED")
                finally:
                    self.current_run = None
                    self.slot.release()

    def list_runs(self, filters, offset, limit):
        items = [read_json(path / "status.json") for path in self.runs.iterdir()
                 if is_run_id(path.name) and (path / "status.json").is_file()]
        matching = [row for row in items if all(row[key] == value for key, value in filters.items())]
        return paginate(sorted(matching, key=lambda row: (row["created_at"], row["run_id"]), reverse=True), offset, limit)

    def run_status(self, run_id):
        return read_json(run_dir(self.runs, run_id) / "status.json")

    def case_result(self, run_id, case_id):
        status = self.run_status(run_id)
        if not identifier(case_id):
            raise missing("用例")
        name = f"case-{case_id}" if status["mode"] == "live" else case_id
        path = self.runs / run_id / "cases" / f"{name}.json"
        if not path.is_file():
            self.case_spec(status["suite_id"], status["suite_version"], case_id)
            raise conflict("CASE_NOT_READY", "该用例仍无评测结果。")
        return read_json(path)

    def report(self, run_id, format="json"):
        directory = run_dir(self.runs, run_id)
        if read_json(directory / "status.json")["status"] != "completed":
            raise conflict("RUN_NOT_COMPLETED", "只有已完成的运行提供完整报告。")
        if format == "html":
            return (directory / "report.html").read_bytes()
        return read_json(directory / "report.json")

    def rule_receipt(self, action, key, digest):
        scope = f"{action}:{key}"
        for workflow in self.workflows:
            previous = self.rule_set(workflow)["receipts"].get(scope)
            if previous is not None:
                return replay(previous, digest)
        return None

    def create_candidate(self, payload, key):
        digest = fingerprint(payload)
        with self.lock:
            self.ensure_open()
            previous = self.rule_receipt("create", key, digest)
            if previous is not None:
                return previous
            fields(payload, ("parent_id", "source", "text"))
            source = payload["source"]
            fields(source, ("run_id", "case_id", "check_id"))
            if not isinstance(payload["text"], str) or not 1 <= len(payload["text"].strip()) <= 500:
                raise invalid("规则需为 1 到 500 字的非空文本。")
            parent = self.rule_version(payload["parent_id"])
            workflow = parent["workflow"]
            rule_set = self.rule_set(workflow)
            if parent["id"] != rule_set["active_id"]:
                raise conflict("BASE_VERSION_CHANGED", "父版本不再是当前生效版本。")
            status = self.run_status(source["run_id"])
            if (status["status"] != "completed" or status["mode"] != RECORD_MODE
                    or status["rule_version_id"] != parent["id"]):
                raise invalid("来源必须是使用父版本的已完成基线。")
            case = self.case_result(source["run_id"], source["case_id"])
            if not any(check["check_id"] == source["check_id"] and check["status"] == "fail" for check in case["checks"]):
                raise invalid("来源检查必须为 fail。")

            version_id = f"{workflow}-v{len(rule_set['versions']) + 1}"
            response = {"id": version_id, "parent_id": parent["id"], "workflow": workflow, "status": "candidate"}
            rule_set["versions"][version_id] = {
                **response, "source": source, "created_at": now(), "validation_run_id": None,
                "rules": [*parent["rules"], {"text": payload["text"].strip()}],
            }
            rule_set["receipts"][f"create:{key}"] = {"digest": digest, "status": 201, "body": response}
            write_json(self.rules / f"{workflow}.json", rule_set)
            return 201, response

    def comparison(self, baseline_id, candidate_id):
        baseline, candidate = self.report(baseline_id), self.report(candidate_id)
        version = self.rule_version(candidate["rule_version_id"], candidate["workflow"])
        suite = self.suite(baseline["suite_id"], baseline["suite_version"])
        return compare(baseline, candidate, version, suite)

    def activate(self, version_id, payload, key):
        digest = fingerprint(payload)
        scope = f"activate:{version_id}"
        with self.lock:
            self.ensure_open()
            previous = self.rule_receipt(scope, key, digest)
            if previous is not None:
                return previous
            fields(payload, ("baseline_run_id", "candidate_run_id"))
            if version_id == "active":
                raise missing("候选版本")
            version = self.rule_version(version_id)
            workflow = version["workflow"]
            rule_set = self.rule_set(workflow)
            if version["status"] != "candidate":
                raise conflict("NOT_A_CANDIDATE", "当前版本不是待验证候选。")
            if version["parent_id"] != rule_set["active_id"]:
                raise conflict("BASE_VERSION_CHANGED", "候选的基线已被其他版本替换。")
            baseline, candidate = payload["baseline_run_id"], payload["candidate_run_id"]
            candidate_status = self.run_status(candidate)
            if candidate_status["mode"] != RECORD_MODE or candidate_status["rule_version_id"] != version_id:
                raise invalid("候选运行实际使用的规则版本不匹配。")
            comparison = self.comparison(baseline, candidate)
            if comparison["gate"] != "pass":
                raise conflict("REGRESSION_NOT_PASSED", "候选未通过回归门槛。", comparison)
            activated_at = now()
            response = {"workflow": workflow, "active_id": version_id, "previous_active_id": version["parent_id"],
                        "validation_run_id": candidate, "activated_at": activated_at}
            rule_set["versions"][version["parent_id"]]["status"] = "archived"
            rule_set["versions"][version_id].update(status="active", baseline_run_id=baseline,
                                                     validation_run_id=candidate, activated_at=activated_at)
            rule_set["active_id"] = version_id
            rule_set["receipts"][f"{scope}:{key}"] = {"digest": digest, "status": 200, "body": response}
            write_json(self.rules / f"{workflow}.json", rule_set)
            return 200, response
