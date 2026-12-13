
"""Application service for suite runs, rule versions, and activation."""

import json
import logging
import threading
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from .agent_registry import AgentRegistry, agent_snapshot, credential
from .case_center import CaseCenter, standards
from .catalog import Catalog, suite_definition
from .checks import DIMENSIONS, EVALUATOR_VERSION, check_definitions, evaluate, evidence
from .data import identifier, normalize_suite, suite_metadata, text
from .explainability import context_for, historical_context, inherit_metadata, preview_suite, project_attempt, resolve
from .records import prepare_records
from .judge import Judge
from .jobs import MAX_PENDING, RunQueue, StageWorkers
from .regression import compare, compare_runs
from .reports import build_report, render_report
from .runner import MODE as EXTERNAL_MODE, execute_case, execution_plan
from .run_progress import cancel, event, progress, public_status
from .store import ApiError, atomic_write, conflict, create_run, fields, fingerprint, invalid, is_run_id, lock_directory, missing, now
from .store import read_json, recover_runs, run_dir, write_json
from .trace_integration import TrialCapture, bind_snapshot
from .trace_protocol import CollectorAccess
from .trace_store import TraceStore


LOGGER = logging.getLogger(__name__)
RUN_STATES = ("queued", "running", "completed", "failed", "cancelled")
RULE_STATES = ("candidate", "active", "archived")
RECORD_MODE = "records"
RUN_MODES = (RECORD_MODE, "fixture", EXTERNAL_MODE, "rescore", "live", "offline", "mock")


def replay(receipt, digest):
    if receipt["digest"] != digest:
        raise conflict("IDEMPOTENCY_CONFLICT", "该 Idempotency-Key 已用于不同的请求。")
    return receipt["status"], receipt["body"]


def paginate(items, offset, limit):
    return {"items": items[offset:offset + limit], "total": len(items), "offset": offset, "limit": limit}


class Backend:
    def __init__(self, root, execution_slot, *, traces=None):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.directory_lock = lock_directory(root)
        # Keep the constructor argument for compatibility with existing callers.
        # The durable scheduler now controls bounded in-flight Runs.
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.closed = False
        self.contexts = {}
        self.active_runs = {}
        self.workers = None
        try:
            self.initialize(root, traces)
            self.jobs = RunQueue(self.runs)
            self.workers = StageWorkers()
            self.workers.start(self.dispatch)
        except Exception:
            self.close()
            raise

    def initialize(self, root, traces):
        self.runs = root / "runs"
        self.rules = root / "rules"
        self.runs.mkdir(exist_ok=True)
        self.rules.mkdir(exist_ok=True)
        self.catalog = Catalog(root)
        self.case_center = CaseCenter(self, root)
        self.agents = AgentRegistry(root)
        self.trace_access = CollectorAccess()
        self.traces = traces if traces is not None else TraceStore(root / "traces.sqlite3")
        self.suites = self.catalog.suites
        for workflow in self.workflows:
            self.ensure_rule_set(workflow)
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
        with self.lock:
            self.ensure_open()
            suite = self.catalog.resolve_suite(payload)
            self.ensure_rule_set(suite["workflow"])
            return self.catalog.save_suite(suite)

    def change_suite(self, suite_id, payload, new_version=False):
        with self.lock:
            self.ensure_open()
            return self.catalog.change_suite(suite_id, payload, self.run_statuses(), new_version)

    def delete_suite(self, suite_id, version):
        with self.lock:
            self.ensure_open()
            return 200, self.catalog.delete_suite(suite_id, version, self.run_statuses())

    def save_case(self, payload, identity=None):
        with self.lock:
            self.ensure_open()
            return self.catalog.save_case(payload, identity, self.run_statuses() if identity else ())

    def close(self):
        with self.condition:
            if self.closed:
                return
            self.closed = True
            self.condition.notify_all()
        try:
            if self.workers is not None:
                self.workers.close()
        finally:
            self.contexts.clear()
            self.directory_lock.close()

    def dispatch(self):
        while True:
            with self.condition:
                while not self.closed:
                    claimed = self.jobs.claim()
                    if claimed is not None:
                        break
                    self.condition.wait()
                else:
                    return
                directory, status = claimed
                context = self.contexts.pop(status["run_id"], None)
                self.active_runs[status["run_id"]] = status
            try:
                if context is None:
                    context = self.restore_job(directory, status)
                self.work(directory, status, *context)
            except Exception as error:
                LOGGER.error("Could not run durable job %s: %s", status["run_id"], type(error).__name__)
                with self.lock:
                    path = directory / "status.json"
                    if not self.stop_if_requested(path, status):
                        self.fail_run(path, status, "JOB_CONTEXT_UNAVAILABLE")
            finally:
                with self.lock:
                    self.active_runs.pop(status["run_id"], None)

    def restore_job(self, directory, status):
        """Only called for a never-claimed job restored from disk."""
        job = read_json(directory / "job.json")
        if job.get("version") != 1:
            raise ValueError("Unsupported job format")
        suite = read_json(directory / "suite.json")
        parameters = read_json(directory / "request.json")["parameters"]
        judge = self.configure_judge(suite, parameters)
        if (judge.snapshot() if judge else None) != status["judge_config"]:
            raise ValueError("Judge configuration has changed")
        agent = None
        if status["mode"] == EXTERNAL_MODE:
            config = self.agents.config(parameters["agent_id"], parameters["agent_config_version"])
            if agent_snapshot(config) != status["agent"]:
                raise ValueError("Agent configuration has changed")
            agent = (config, credential(config["auth"]))
        records = job["execution_plan"] if agent else read_json(directory / "records.json")
        return suite, records, judge, agent

    def ensure_open(self):
        if self.closed:
            raise ApiError(503, "SERVER_STOPPING", "服务正在停止。")
        self.ensure_catalog_ready()

    def ensure_catalog_ready(self):
        if self.catalog.journal.exists():
            raise ApiError(503, "CASE_CENTER_RECOVERY_REQUIRED", "Case 中心有待恢复的写入，请重启服务完成恢复。")

    def suite(self, suite_id, version):
        if not isinstance(suite_id, str) or not isinstance(version, str):
            raise invalid("suite_id 与 suite_version 必须为字符串。")
        suite = self.suites.get((suite_id, version))
        if suite is None:
            raise missing("套题版本")
        return suite

    def list_suites(self, workflow, offset, limit):
        items = [suite_metadata(suite) for suite in self.suites.values()
                 if workflow is None or suite["workflow"] == workflow]
        return paginate(items, offset, limit)

    def list_cases(self, suite_id, version, offset, limit, detailed=False):
        suite = self.suite(suite_id, version) if version else self.catalog.latest_suite(suite_id)
        keys = ("case_id", "title", "input", "input_ref")
        if detailed:
            keys += ("case_version", "description", "turns", "tags", "enabled")
        items = [{key: case[key] for key in keys} for case in suite["cases"]]
        return paginate(items, offset, limit)

    def case_spec(self, suite_id, version, case_id):
        suite = self.suite(suite_id, version)
        case = next((row for row in suite["cases"] if row["case_id"] == case_id), None)
        if case is None:
            raise missing("用例")
        return {**case, "checks": check_definitions(case), "explanation": context_for(case)}

    def validate_suite(self, payload):
        with self.lock:
            return 200, preview_suite(self.catalog.resolve_suite(payload))

    def suite_preview(self, suite_id, version):
        return preview_suite(self.suite(suite_id, version))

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

    def save_agent(self, payload, key, identity=None):
        with self.lock:
            self.ensure_open()
            return self.agents.save(payload, identity, key, fingerprint([identity, payload]))

    def selected_evaluator(self, suite, payload):
        if "evaluator_version_id" not in payload:
            return suite
        from .evaluator_center import apply_to_suite
        return apply_to_suite(self, suite, payload["evaluator_version_id"])[0]

    def start_external(self, payload, key, digest, traffic_source=None):
        fields(payload, ("mode", "agent_id", "agent_config_version", "suite_id", "suite_version"),
               ("repeat_count", "judge_profile", "judge_model", "evaluator_version_id", "environment_id"))
        config = self.agents.config(payload["agent_id"], payload["agent_config_version"])
        suite = self.selected_evaluator(self.suite(payload["suite_id"], payload["suite_version"]), payload)
        repeat = payload.get("repeat_count", 1)
        if "environment_id" in payload and not identifier(payload["environment_id"]):
            raise invalid("environment_id 须为有效的环境标识。")
        plan = execution_plan(suite, config, repeat, payload.get("environment_id"))
        secret = credential(config["auth"])
        judge = self.configure_judge(suite, payload)
        return self.begin(payload, key, digest, suite, plan, [], judge, EXTERNAL_MODE, repeat,
                          None, agent=(config, secret), traffic_source=traffic_source)

    def start(self, payload, key, published_only=False, *, traffic_source=None):
        digest = fingerprint(payload if traffic_source is None else {"payload": payload, "traffic_source": traffic_source})
        with self.lock:
            self.ensure_open()
            has_suite = isinstance(payload, dict) and {"suite_id", "suite_version"} <= payload.keys()
            if published_only and not has_suite:
                raise invalid("须选择评测集及其版本。")
            if has_suite:
                selected = self.suite(payload["suite_id"], payload["suite_version"])
                lifecycle = selected.get("lifecycle", "legacy")
                if lifecycle == "draft" or published_only and lifecycle != "published":
                    raise conflict("SUITE_NOT_PUBLISHED", "请先发布评测集版本再发起评测。")
            if key in self.receipts:
                return replay(self.receipts[key], digest)

            if isinstance(payload, dict) and payload.get("mode") == EXTERNAL_MODE:
                return self.start_external(payload, key, digest, traffic_source)

            fields(payload, ("suite_id", "suite_version"),
                   ("mode", "rule_version_id", "records", "fixtures", "repeat_count", "judge_profile", "judge_model", "evaluator_version_id"))
            mode = payload.get("mode", RECORD_MODE)
            if mode not in (RECORD_MODE, "fixture"):
                raise invalid("新建运行的 mode 须为 records、fixture 或 external_http。")
            source_key = "fixtures" if mode == "fixture" else "records"
            if source_key not in payload or ("records" in payload and "fixtures" in payload):
                raise invalid("执行数据字段须与 mode 对应。")
            if payload.get("rule_version_id") is not None and "evaluator_version_id" in payload:
                raise invalid("不能同时选择旧规则版本和独立 Evaluator 版本。")
            suite = self.selected_evaluator(self.suite(payload["suite_id"], payload["suite_version"]), payload)
            version = None
            if payload.get("rule_version_id") is not None:
                version = self.rule_version(payload["rule_version_id"], suite["workflow"])
                if payload["rule_version_id"] != version["id"]:
                    raise invalid("提交运行时须固定实际规则版本 ID。")
            raw = payload[source_key]
            repeat = payload.get("repeat_count", 1)
            records = prepare_records(suite, version, raw, mode, repeat)
            judge = self.configure_judge(suite, payload)
            return self.begin(payload, key, digest, suite, records, raw, judge, mode, repeat,
                              version["id"] if version else None)

    @staticmethod
    def configure_judge(suite, payload):
        profile = payload.get("judge_profile", "off")
        model = payload.get("judge_model")
        if profile not in ("off", "llm") or (model is not None and (not text(model) or profile != "llm")):
            raise invalid("judge_profile 须为 off 或 llm。judge_model 仅用于启用裁判时。")
        active = any(spec.get("type") == "judge" and spec.get("applicable", True)
                     for case in suite["cases"] if case["enabled"] for spec in check_definitions(case))
        if profile == "off" or not active:
            return None
        judge = Judge.from_env(model.strip()) if model else Judge.from_env()
        if not judge:
            raise ApiError(503, "JUDGE_NOT_CONFIGURED", "请先配置 LLM 裁判端点和密钥。")
        return judge

    def begin(self, payload, key, digest, suite, records, raw, judge, mode, repeat, rule_version_id,
              *, source=None, agent=None, traffic_source=None):
        run_id = uuid4().hex
        previous_source = source.get("traffic_source") if source else None
        traffic_source = traffic_source or previous_source or ("fixture" if mode == "fixture" else "offline")
        records = [{**row, "run_id": run_id, "traffic_source": traffic_source} for row in records]
        receipt = {"digest": digest, "status": 202,
                   "body": {"run_id": run_id, "status_url": f"/api/v1/runs/{run_id}"}}
        case_versions = {case["case_id"]: case["case_version"] for case in suite["cases"] if case["enabled"]}
        snapshot = suite.get("scoring_snapshot")
        scoring_revision = fingerprint(snapshot or [
            {"case_id": case["case_id"], "expected": case["expected"], "checks": case["checks"]}
            for case in suite["cases"] if case["enabled"]])
        kinds = {row.get("data_kind", "submitted") for row in records}
        status = {
            "run_id": run_id, "status": "queued", "traffic_source": traffic_source, "data_kind": next(iter(kinds)) if len(kinds) == 1 else "mixed", "suite_id": suite["suite_id"], "suite_title": suite["title"],
            "suite_version": suite["suite_version"], "workflow": suite["workflow"], "mode": mode,
            "rule_version_id": rule_version_id, "environment_id": records[0]["environment_id"],
            "evaluator_version": EVALUATOR_VERSION, "judge_profile": judge.profile_id() if judge else "off",
            "judge_config": judge.snapshot() if judge else None, "case_versions": case_versions,
            "catalog_case_versions": {key: case_versions[key] for key in suite["catalog_case_ids"] if key in case_versions},
            "repeat_count": repeat, "scoring_revision": scoring_revision,
            "source_run_id": source["run_id"] if source else None,
            "record_source_run_id": (source.get("record_source_run_id") or source["run_id"]) if source else run_id,
            "execution_source": source.get("execution_source", source["mode"]) if source else mode,
            "finished_cases": 0, "total_cases": len(records), "current_case_id": None, "current_repeat_index": None,
            "created_at": now(), "started_at": None, "finished_at": None, "error": None, "report_url": None,
        }
        if selected := suite.get("evaluator_snapshot"):
            status.update(evaluator_version_id=selected["version_id"], evaluator_snapshot_hash=selected["snapshot_hash"])
        if agent:
            status.update(agent=agent_snapshot(agent[0]), total_suite_cases=len(case_versions),
                          current_external_task_id=None)
        elif source and source.get("agent"):
            status.update(agent=source["agent"], total_suite_cases=len(case_versions))
        request = {"idempotency_key": key, "receipt": receipt,
                   "parameters": {field: payload[field] for field in payload if field not in ("records", "fixtures")}}
        progress(status)
        event(status, "progress.updated")
        if len(self.jobs.pending()) >= MAX_PENDING:
            raise conflict("RUN_BUSY", "评测队列已满，请稍后重试。", {"pending_limit": MAX_PENDING})
        create_run(self.runs, run_id, request, [] if agent else records, status, suite=suite, raw=raw,
                   job={"version": 1, "execution_plan": records if agent else None})
        self.receipts[key] = receipt
        # Live configuration remains only in memory. On restart the frozen
        # reference is reloaded and checked; no credential is persisted.
        self.contexts[run_id] = (suite, records, judge, agent)
        self.condition.notify_all()
        return receipt["status"], receipt["body"]

    def cancel_run(self, run_id, *, allow_running=False):
        with self.lock:
            self.ensure_open()
            path = run_dir(self.runs, run_id) / "status.json"
            status = self.read_run_state(run_id)
            if status["status"] == "cancelled":
                return 200, public_status(status)
            if status["status"] == "running" and allow_running and run_id in self.active_runs:
                active = self.active_runs[run_id]
                if not active.get("cancel_requested_at"):
                    requested = {**active, "cancel_requested_at": now()}
                    event(requested, "run.cancellation_requested")
                    write_json(path, requested)
                    active.update(requested)
                return 202, public_status(active)
            if status["status"] != "queued" or status["started_at"] is not None:
                raise conflict("RUN_NOT_QUEUED", "只有尚未开始的排队运行可以取消。")
            cancel(status, now())
            write_json(path, status)
            self.contexts.pop(run_id, None)
            return 200, public_status(status)

    def rescore(self, run_id, payload, key, *, allow_draft_evaluator=False):
        digest = fingerprint({"source_run_id": run_id, "body": payload})
        with self.lock:
            self.ensure_open()
            if key in self.receipts:
                return replay(self.receipts[key], digest)
            fields(payload, (), ("judge_profile", "judge_model", "scoring", "trace_snapshots", "evaluator_version_id"))
            source = self.run_status(run_id)
            if source["status"] != "completed":
                raise conflict("RUN_NOT_COMPLETED", "只能对已完成运行进行重新评分。")
            directory = run_dir(self.runs, run_id)
            suite_path = directory / "suite.json"
            suite = read_json(suite_path) if suite_path.is_file() else self.suite(source["suite_id"], source["suite_version"])
            records = read_json(directory / "records.json")
            import_path = directory / "source-records.json"
            raw = read_json(import_path) if import_path.is_file() and source["mode"] != EXTERNAL_MODE else records
            repeat = source.get("repeat_count", 1)
            if not suite_path.is_file():
                version_id = source.get("rule_version_id")
                version = self.rule_version(version_id, suite["workflow"]) if version_id else None
                records = prepare_records(suite, version, raw, RECORD_MODE, repeat)
            selected_snapshots = payload.get("trace_snapshots", {})
            if not isinstance(selected_snapshots, dict):
                raise invalid("trace_snapshots 须按 Trial ID 指定快照。")
            trials = {record["trial_id"]: index for index, record in enumerate(records) if record.get("trial_id")}
            for trial_id, snapshot_id in selected_snapshots.items():
                if trial_id not in trials or not isinstance(snapshot_id, str):
                    raise invalid("快照须属于待重评分的 Trial。")
                snapshot = self.traces.read_snapshot(snapshot_id)
                if snapshot["trial_id"] != trial_id:
                    raise invalid("快照须属于待重评分的 Trial。")
                index = trials[trial_id]
                records[index] = bind_snapshot(records[index], snapshot)
            scoring = payload.get("scoring", {})
            if "evaluator_version_id" in payload and scoring:
                raise invalid("请选择发布的 Evaluator 或手工修改评分标准，不能同时使用。")
            if not isinstance(scoring, dict):
                raise invalid("scoring 须为以 case_id 为键的对象。")
            definition = suite_definition(suite)
            by_id = {case["case_id"]: case for case in definition["cases"] if case["enabled"]}
            inherit = {}
            for identity, changes in scoring.items():
                if identity not in by_id:
                    raise invalid("scoring 包含未知或禁用的用例。")
                fields(changes, (), ("expected", "checks", "rubric", "guard_for", "explainability",
                                     "expected_behavior", "expected_outcome"))
                if "explainability" not in changes and "explainability" in by_id[identity]:
                    inherit[identity] = dict(by_id[identity])
                    by_id[identity].pop("explainability")
                by_id[identity].update(changes)
            normalized = normalize_suite(definition)
            for case in normalized["cases"]:
                if case["case_id"] in inherit:
                    inherit_metadata(inherit[case["case_id"]], case)
            normalized.update({key: suite[key] for key in ("created_at", "updated_at", "catalog_case_ids")})
            if "scoring_snapshot" in suite:
                normalized["scoring_snapshot"] = {**suite["scoring_snapshot"],
                                                  "cases": [standards(case) for case in normalized["cases"]]}
            if scoring and "scoring_snapshot" in normalized:
                normalized["scoring_snapshot"].pop("evaluator", None)
            elif suite.get("evaluator_snapshot"):
                normalized["evaluator_snapshot"] = suite["evaluator_snapshot"]
            if allow_draft_evaluator:
                from .evaluator_center import apply_to_suite
                normalized, _ = apply_to_suite(self, normalized, payload["evaluator_version_id"], allow_draft=True)
            else:
                normalized = self.selected_evaluator(normalized, payload)
            judge = self.configure_judge(normalized, payload)
            return self.begin(payload, key, digest, normalized, records, raw, judge, "rescore", repeat,
                              source.get("rule_version_id"), source=source)

    @staticmethod
    def fail_run(path, status, code):
        if status["mode"] == EXTERNAL_MODE:
            status["current_external_task_id"] = None
        status.update(status="failed", current_case_id=None, current_repeat_index=None, finished_at=now(),
                      error={"code": code, "message": "评测未能完成。"}, report_url=None)
        progress(status)
        event(status, "run.failed")
        write_json(path, status)

    @staticmethod
    def stop_if_requested(path, status):
        if not status.get("cancel_requested_at"):
            return False
        cancelled = dict(status)
        cancel(cancelled, now())
        write_json(path, cancelled)
        status.update(cancelled)
        return True

    def start_trial(self, path, status, record, filename, agent):
        with self.lock:
            if self.stop_if_requested(path, status):
                return None
            capture = None
            if agent:
                config, secret = agent
                capture = TrialCapture(self.traces, record, config, (*self.trace_access.secrets.values(), secret),
                                       config["agent_id"] in self.trace_access.secrets)
                status["current_external_task_id"] = None
            trial_id = capture.trial_id if capture else uuid5(
                NAMESPACE_URL, f"/api/v1/runs/{status['run_id']}/trials/{filename}").hex
            trial = {"trial_id": trial_id, "case_id": record["case_id"], "repeat_index": record["repeat_index"]}
            status.update(current_case_id=trial["case_id"], current_repeat_index=trial["repeat_index"])
            progress(status, "executing" if agent else "evaluating")
            event(status, "trial.started", **trial)
            write_json(path, status)
            return trial, capture

    def evaluate_trial(self, path, status, trial, case, record, judge, categories):
        with self.lock:
            if "current_external_task_id" in status:
                status["current_external_task_id"] = None
            progress(status, "evaluating")
            event(status, "evaluation.started", **trial)
            write_json(path, status)
        return self.score_case(case, record, judge, status["run_id"], categories)

    def work(self, directory, status, suite, records, judge, agent):
        path = directory / "status.json"
        try:
            rows, collected_records, external_tasks = [], [], []
            if agent:
                (directory / "executions").mkdir()
            case_map = {case["case_id"]: case for case in suite["cases"]}
            for record in records:
                case = case_map[record["case_id"]]
                filename = f"{case['case_id']}.{record['repeat_index']}.json"
                categories = suite.get("evaluator_snapshot", {}).get("categories", {}).get(case["case_id"])

                def submitted(turn, identity):
                    with self.lock:
                        external_tasks.append({"case_id": case["case_id"], "repeat_index": record["repeat_index"],
                                               "turn_index": turn, "task_id": identity})
                        write_json(directory / "external-tasks.json", external_tasks)
                        status["current_external_task_id"] = identity
                        write_json(path, status)

                def first_stage():
                    started = self.start_trial(path, status, record, filename, agent)
                    if started is None:
                        return None
                    trial, capture = started
                    if agent:
                        config, secret = agent
                        return trial, execute_case(record, case, suite, config, secret, submitted, capture)
                    return trial, self.evaluate_trial(path, status, trial, case, record, judge, categories)

                first_worker = self.workers.execution if agent else self.workers.evaluation
                completed = first_worker.submit(first_stage).result()
                if completed is None:
                    return
                trial, result = completed
                if agent:
                    record = result
                    record["traffic_source"] = status.get("traffic_source", "offline")
                    with self.lock:
                        write_json(directory / "executions" / filename, record)
                    collected_records.append(record)
                    result = self.workers.evaluation.submit(
                        self.evaluate_trial, path, status, trial, case, record, judge, categories).result()
                with self.lock:
                    write_json(directory / "cases" / filename, result)
                    rows.append(result)
                    status["finished_cases"] = len(rows)
                    failed = bool(result.get("evaluation_error") or (record.get("execution") or {}).get("status") == "failed")
                    progress(status, failed_trial=failed)
                    event(status, "evaluation.completed", **trial)
                    event(status, "trial.failed" if failed else "trial.completed", **trial)
                    event(status, "progress.updated", **trial)
                    write_json(path, status)
            with self.lock:
                if self.stop_if_requested(path, status):
                    return
                final_status = {**status, "status": "completed", "current_case_id": None, "current_repeat_index": None,
                                "finished_at": now(), "report_url": f"/api/v1/runs/{status['run_id']}/report"}
                if agent:
                    final_status["current_external_task_id"] = None
            progress(final_status)
            event(final_status, "run.completed")
            report = build_report(public_status(final_status), rows, suite)
            html = render_report(report)
            with self.lock:
                if self.stop_if_requested(path, status):
                    return
                if agent:
                    write_json(directory / "records.json", collected_records)
                write_json(directory / "report.json", report)
                atomic_write(directory / "report.html", html)
                write_json(path, final_status)
        except Exception as error:
            LOGGER.error("Evaluation failed for run %s: %s", status["run_id"], type(error).__name__)
            with self.lock:
                if not self.stop_if_requested(path, status):
                    self.fail_run(path, status, "RUN_FAILED")

    @staticmethod
    def score_case(case, record, judge, run_id, categories=None):
        view = dict(record)
        try:
            callback = (lambda spec: judge.evaluate(case, view, spec)) if judge else {}
            result = evaluate(case, view, callback)
        except Exception:
            LOGGER.error("Case evaluation failed for run %s and case %s", run_id, case["case_id"])
            reason = "用例评测处理失败。"
            checks = [{**spec, **evidence("unknown", reason)} for spec in check_definitions(case)]
            result = {**view, "case_status": "unknown", "checks": checks,
                      "rule_results": [check for check in checks if check.get("type") != "judge"],
                      "judge_results": [check for check in checks if check.get("type") == "judge"],
                      "dimensions": {dim: "unknown" if any(check["dimension"] == dim for check in checks) else "na"
                                     for dim in DIMENSIONS},
                      "evaluation_error": {"code": "CASE_EVALUATION_FAILED", "message": reason}}
        if categories is not None:
            from .evaluator_center import gate_status
            for check in result["checks"]:
                check["category"] = categories.get(check["check_id"], "diagnostic")
            gate = gate_status(result["checks"])
            if gate == "pass" and record.get("execution", {}).get("status") == "failed":
                gate = "unknown"
            result.update(gate_status=gate, case_status=gate)
        if record.get("trace_snapshot_id"):
            for check in result["checks"]:
                links = [resolve(record, ref).get("span_ref") for ref in check["evidence_refs"]]
                check["trace_evidence_refs"] = [link for link in links if link is not None]
        result.update(title=case["title"], input=case["input"], case_turns=case["turns"])
        return result

    def run_statuses(self):
        # Readers use the same lock as status.json replacement on Windows.
        with self.lock:
            return [public_status(read_json(path / "status.json")) for path in self.runs.iterdir()
                    if is_run_id(path.name) and (path / "status.json").is_file()]

    def list_runs(self, filters, offset, limit):
        matching = [row for row in self.run_statuses() if all(row.get(key) == value for key, value in filters.items())]
        return paginate(sorted(matching, key=lambda row: (row["created_at"], row["run_id"]), reverse=True), offset, limit)

    def run_status(self, run_id):
        return public_status(self.read_run_state(run_id))

    def read_run_state(self, run_id):
        with self.lock:
            directory = run_dir(self.runs, run_id)
            status = read_json(directory / "status.json")
            if status["status"] == "cancelled" and status.get("finished_cases"):
                completed = {path.stem.rpartition(".")[0] for path in (directory / "cases").glob("*.json")}
                status["completed_case_ids"] = sorted(completed & status.get("case_versions", {}).keys())
            return status

    def case_result(self, run_id, case_id, index=None):
        status = self.run_status(run_id)
        if not identifier(case_id):
            raise missing("用例")
        directory = self.runs / run_id / "cases"
        if "repeat_count" in status:
            if case_id not in status["case_versions"]:
                raise missing("用例")
            count = status["repeat_count"]
            if index is not None and not 0 <= index < count:
                raise missing("用例执行轮次")
            indexes = range(count) if index is None else [index]
            paths = [directory / f"{case_id}.{attempt}.json" for attempt in indexes]
            rows = [read_json(path) for path in paths if path.is_file()]
            if not rows:
                raise conflict("CASE_NOT_READY", "该用例仍无评测结果。")
            return {**rows[0], "attempts": rows} if index is None and count > 1 else rows[0]
        name = f"case-{case_id}" if status["mode"] == "live" else case_id
        path = directory / f"{name}.json"
        if index not in (None, 0):
            raise missing("用例执行轮次")
        if not path.is_file():
            self.case_spec(status["suite_id"], status["suite_version"], case_id)
            raise conflict("CASE_NOT_READY", "该用例仍无评测结果。")
        return read_json(path)

    def case_explanation(self, run_id, case_id, index=None):
        directory = run_dir(self.runs, run_id)
        status = self.run_status(run_id)
        result = self.case_result(run_id, case_id, index)
        rows = result.get("attempts", [result])
        path = directory / "suite.json"
        context, origin = None, "persisted_result"
        if path.is_file():
            case = next((case for case in read_json(path).get("cases", []) if case["case_id"] == case_id), None)
            if case is not None:
                context, origin = context_for(case), "run_snapshot"
        if context is None and status.get("status") == "completed":
            contexts = self.report(run_id).get("case_contexts", {})
            if case_id in contexts:
                context, origin = contexts[case_id], "report_snapshot"
        if context is None:
            context = historical_context(rows[0])
        return {"version": "1", "run_id": run_id, "case_id": case_id,
                "case_version": context.get("case_version"), "scoring_revision": status.get("scoring_revision"),
                "context_origin": origin, "context": context,
                "attempts": [project_attempt(row, context) for row in rows]}

    def records(self, run_id):
        with self.lock:
            directory = run_dir(self.runs, run_id)
            raw = directory / "source-records.json"
            normalized = read_json(directory / "records.json")
            status = read_json(directory / "status.json")
            if status["mode"] == EXTERNAL_MODE:
                if status["status"] != "completed" and not normalized:
                    paths = [directory / "executions" / f"{identity}.{index}.json"
                             for identity in status["case_versions"] for index in range(status["repeat_count"])]
                    normalized = [read_json(path) for path in paths if path.is_file()]
                tasks = directory / "external-tasks.json"
                return {"run_id": run_id, "records": normalized, "source_records": normalized,
                        "external_tasks": read_json(tasks) if tasks.is_file() else []}
            return {"run_id": run_id, "records": normalized, "source_records": read_json(raw) if raw.is_file() else normalized}

    def report(self, run_id, format="json"):
        if self.read_run_state(run_id)["status"] != "completed":
            raise conflict("RUN_NOT_COMPLETED", "只有已完成的运行提供完整报告。")
        directory = self.runs / run_id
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
            if (status["status"] != "completed" or status["mode"] != RECORD_MODE or status.get("repeat_count", 1) != 1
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

    def comparison(self, baseline_id, candidate_id, candidate_gate=False):
        baseline, candidate = self.report(baseline_id), self.report(candidate_id)
        result = compare_runs(baseline, candidate)
        rule_version = candidate.get("rule_version_id")
        if rule_version and candidate["mode"] == RECORD_MODE and candidate.get("repeat_count", 1) == 1:
            if candidate["workflow"] in self.workflows:
                version = self.rule_version(rule_version, candidate["workflow"])
                if version.get("source") is not None and (candidate_gate or baseline["rule_version_id"] == version["parent_id"]):
                    suite = self.suite(candidate["suite_id"], candidate["suite_version"])
                    legacy = compare(baseline, candidate, version, suite)
                    result.update(gate=legacy["gate"], reasons=legacy["reasons"],
                                  comparable=legacy["comparable"], changes=legacy["changes"])
        return result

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
            if (candidate_status["mode"] != RECORD_MODE or candidate_status["rule_version_id"] != version_id
                    or candidate_status.get("repeat_count", 1) != 1):
                raise invalid("候选运行实际使用的规则版本不匹配。")
            comparison = self.comparison(baseline, candidate, candidate_gate=True)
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
