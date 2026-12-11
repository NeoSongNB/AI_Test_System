"""Online evidence sampling, scoring and operator workflows."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import json
import logging
import re
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from .settings import Settings
from .checks import EVALUATOR_VERSION, combine, evaluate
from .evaluator_center import EvaluatorCenter
from .online_metrics import (DIMENSIONS, GRAINS, OBSERVED, epoch, evidence_ref, finite, group_tasks, label, monitoring,
                             now_seconds, percentile, rate, read_traces, root_agent, timestamp, trace_stats)
from .online_operations import OnlineOperations
from .online_policy import VALIDATORS
from .online_storage import OnlineStore, encode
from .reports import distribution, rates
from .service import fields, fingerprint
from .store import ApiError, conflict, invalid, missing

LOGGER = logging.getLogger(__name__)
PRIVATE_FIELDS = re.compile(r"^(?:password|authorization|apikey|cookie|setcookie|secret|accesstoken|privatekey|"
                            r"email|phone|mobile|address|fullname|identitynumber|idcard)$")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
MAX_PENDING = 1000
COLLECTION_IDLE_SECONDS = 300
EVALUATION_STATES = ("pending", "running", "completed", "failed", "cancelled")


def clean(value):
    if isinstance(value, str):
        return PHONE.sub("[REDACTED]", EMAIL.sub("[REDACTED]", value))
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()
                if not PRIVATE_FIELDS.fullmatch(re.sub("[^a-z0-9]", "", key.lower()))}
    return value


def redacted(value):
    if isinstance(value, str):
        return "[REDACTED]" in value
    if isinstance(value, (dict, list)):
        return any(redacted(item) for item in (value.values() if isinstance(value, dict) else value))
    return False


def snapshot(identity, rows, traces):
    refs = [evidence_ref(row) for row in rows]
    options = [(trace, root_agent(trace["spans"])) for trace in traces]
    finals = [pair for pair in options if (pair[0].get("metadata") or {}).get("task_phase") == "final"]
    trace, root = (finals or options)[0] if len(finals or options) == 1 else ({}, None)
    root = root or {}
    capture = clean({name: root[name] for name in ("input", "output") if name in root})
    capture = {name: value for name, value in capture.items()
               if not redacted(value) and value == root[name]}
    observed_trace = all(row["collection_status"] in OBSERVED for row in rows)
    events, trace_spans = [], []
    for entry in traces:
        for span in entry["spans"]:
            if len(events) >= 500:
                break
            safe_fields = {name: clean(span[name]) for name in ("input", "output", "metadata") if name in span}
            safe_fields = {name: value for name, value in safe_fields.items()
                           if value == span[name] and not redacted(value) and len(encode(value).encode()) <= 4096}
            if len(trace_spans) < 100:
                trace_spans.append({**{key: span[key] for key in ("span_id", "name", "type", "status", "duration_ms")},
                                   **safe_fields, "trace_ref": evidence_ref(entry, span["span_id"], span.get("source"))})
            events.append({"id": entry["trace_id"] + ":" + span["span_id"], "seq": len(events) + 1,
                           "type": span["type"], "data": {"name": span["name"], "status": span["status"]}})
    metadata = trace.get("metadata") or {}
    trusted = "import" in trace.get("sources", []) and metadata.get("outcome_verified") is True
    business_state = clean(metadata.get("outcome")) if trusted else None
    if business_state != metadata.get("outcome") or redacted(business_state):
        business_state = None
    row = rows[0]
    metric = trace_stats(trace) if trace else {}
    record = {"record_version": "1", "source": "online", "data_kind": "online", "source_task_id": row["task_id"],
              "environment_id": row["environment_id"], "execution": {
                  "status": {"ok": "completed", "cancelled": "cancelled", "timeout": "failed",
                             "error": "failed"}.get(metric.get("status"))},
              "trace": events, "trace_spans": trace_spans,
              "trace_spans_complete": observed_trace and len(events) == len(trace_spans), "metrics": {"agent_elapsed_ms": metric.get("duration"),
                                           "agent_tokens": metric.get("tokens"), "agent_cost": metric.get("cost")},
              "turns": [capture] if capture else [], **capture,
              "observation": {"input_output": "output" in capture, "trace": observed_trace and len(events) < 500,
                              "token_usage": metric.get("tokens") is not None, "cost": metric.get("cost") is not None,
                              "business_state": business_state is not None, "artifacts": False}}
    if business_state is not None:
        record["business_state"] = business_state
    if record["execution"]["status"] is None:
        record["execution"].pop("status")
    if root:
        refs = [dict(ref, span_id=root["span_id"], source=root.get("source")) if ref["trace_id"] == trace["trace_id"] else ref for ref in refs]
    reference = clean(metadata.get("reference")) if trusted else None
    if not isinstance(reference, dict) or reference != metadata.get("reference") or redacted(reference):
        reference = None
    artifacts = clean(metadata.get("artifacts")) if trusted else None
    if isinstance(artifacts, list) and artifacts == metadata.get("artifacts") and not redacted(artifacts):
        record["artifacts"] = artifacts
        record["observation"]["artifacts"] = True
    context = clean(metadata.get("business_context")) if trusted else None
    return {"online_execution_id": identity, "record": record, "trace_refs": refs, "reference": reference,
            "business_context": context,
            "agent_id": row["agent_id"], "agent_version": row["agent_version"], "task_type": row["task_type"],
            "environment_id": row["environment_id"], "task_id": row["task_id"],
            "evidence_status": "complete" if observed_trace and len(capture) == 2 else "partial",
            "execution_status": metric.get("status"), "started_at": timestamp(min(row["time"] for row in rows))}


def policy_matches(row, policy):
    conditions = policy["filters"]
    if "versions" in conditions and row["agent_version"] not in conditions["versions"]:
        return False
    for key in ("status", "exception"):
        if key in conditions and row[key] != conditions[key]:
            return False
    for key, field in (("min_ms", "duration"), ("max_ms", "duration"), ("min_tokens", "tokens"),
                       ("max_tokens", "tokens")):
        if key in conditions and (row[field] is None or
                                  (row[field] < conditions[key] if key.startswith("min") else row[field] > conditions[key])):
            return False
    return True


def same_rescore_scope(original, proposed):
    return original.get("agent_id") == proposed.get("agent_id") and all(
        original["evaluator"].get(field) == proposed["evaluator"].get(field)
        for field in ("suite_id", "case_id")
    )


def scoring(frozen, evaluator, policy):
    if evaluator["engine_version"] != EVALUATOR_VERSION:
        raise ValueError("Evaluator runtime version unavailable")
    # Reference-dependent checks require a reference accompanying this exact business task.
    from .assertions import MISSING, get_value, path_parts
    reference = frozen.get("reference") or {}
    def has_reference(check):
        if "expected_ref" not in check:
            return True
        parts = path_parts(check["expected_ref"])
        if parts and parts[0] == "expected" and "expected" not in reference:
            parts = parts[1:]
        return get_value(reference, parts) is not MISSING
    definitions = [check for check in evaluator["checks"] if has_reference(check)]
    result = evaluate({"checks": definitions, "expected": reference}, frozen["record"], {})
    checks = {check["check_id"]: check for check in result["checks"]}
    for check in evaluator["checks"]:
        if check["check_id"] not in checks:
            checks[check["check_id"]] = {**check, "status": "na" if check.get("applicable") is False else "unknown",
                                         "reason": "缺少该业务任务的参考答案。", "evidence_refs": []}
    result = [checks[check["check_id"]] for check in evaluator["checks"]]
    categories = evaluator.get("categories", {})
    for check in result:
        if check["check_id"] in categories:
            check["category"] = categories[check["check_id"]]
        refs = []
        for path in check["evidence_refs"]:
            match = re.match(r"^trace_spans\[(\d+)\]", path)
            if match and int(match[1]) < len(frozen["record"]["trace_spans"]):
                refs.append(frozen["record"]["trace_spans"][int(match[1])]["trace_ref"])
            else:
                refs.extend(frozen["trace_refs"])
        check["trace_refs"] = list({encode(ref): ref for ref in refs}.values())
    required = [check["status"] for check in result if check["required"]]
    return {"rubric_results": result, "quality": combine(required if categories else (check["status"] for check in result)),
            "required_status": combine(required), "judge_usage": {"calls": 0, "cost": 0},
            "sampling_mode": policy["mode"]}


class OnlineCenter(OnlineOperations):
    def __init__(self, root, backend, *, background=True, retention=None, store=None):
        self.backend = backend
        self.store = store if store is not None else OnlineStore(root / "online.sqlite3")
        self.store.recover()
        self.stop = Event()
        self.wakeup = Event()
        self.inflight = None
        self.retention = Settings().online_retention_days if retention is None else retention
        self.threads = []
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="online-scoring")
        if background:
            self.threads = [Thread(target=target, daemon=True, name=name)
                            for target, name in ((self.schedule_loop, "online-scheduler"), (self.worker_loop, "online-worker"))]
            for thread in self.threads:
                thread.start()

    def close(self):
        self.stop.set()
        self.wakeup.set()
        for thread in self.threads:
            thread.join()
        self.executor.shutdown(wait=True, cancel_futures=True)

    @property
    def traces(self):
        return getattr(self.backend, "traces", None)

    @staticmethod
    def window(filters):
        end = epoch(filters["end"]) if "end" in filters else now_seconds()
        start = epoch(filters["start"]) if "start" in filters else end - 86400
        if not 0 < end - start <= 31 * 86400:
            raise invalid("查询区间必须大于 0 且不超过 31 天。")
        filters = {key: value for key, value in filters.items() if key in DIMENSIONS}
        if any(not label(value) for value in filters.values()):
            raise invalid("筛选值必须为非空文本。")
        return start, end, filters

    def monitor(self, options):
        start, end, filters = self.window(options)
        grain_name = options.get("grain", "hour")
        if grain_name not in GRAINS or (end - start) / GRAINS[grain_name] > 1500:
            raise invalid("请为当前时间范围选择合适的分钟、小时或天粒度。")
        rows = [trace_stats(trace) for trace in read_traces(self.traces, start, end, filters)]
        result = monitoring(rows, start, end, GRAINS[grain_name], filters)
        result["overview"].update(collector_available=self.traces is not None, start=timestamp(start), end=timestamp(end),
                                  alert_count=sum(alert["status"] in ("pending", "acknowledged")
                                                  for alert in self.alerts(start=start, end=end, filters=filters)))
        return result

    def configurations(self, kind):
        with self.store.connect() as db:
            return self.store.configs(db, kind)

    def configure(self, kind, identity, payload, key):
        digest = fingerprint(payload)
        action = kind + ":" + (identity or "create")
        fields(payload, ("revision",) if identity else (), tuple(payload) if isinstance(payload, dict) else ())
        with self.backend.lock, self.store.connect(write=True) as db:
            self.backend.ensure_open()
            previous = self.store.receipt(db, action, key, digest)
            if previous:
                return previous
            proposed = dict(payload)
            revision = proposed.pop("revision", None)
            if identity:
                current = self.store.config(db, kind, identity)
                if type(revision) is not int or revision != current["revision"]:
                    raise conflict("ONLINE_REVISION_CHANGED", "配置已更新，请刷新后再编辑。")
                base = {k: v for k, v in current.items() if k not in {"id", "revision", "updated_at", "evaluator_version"}}
                if kind == "policy":
                    base["evaluator"] = {k: base["evaluator"][k] for k in ("suite_id", "suite_version", "case_id", "evaluator_version_id") if k in base["evaluator"]}
                proposed = {**base, **proposed}
            elif len(self.store.configs(db, kind)) >= 100:
                raise conflict("ONLINE_CONFIG_LIMIT", "当前配置数量已达上限。")
            if not label(proposed.get("name")) or type(proposed.get("enabled", False)) is not bool:
                raise invalid("请提供配置名称及有效的启用状态。")
            if kind == "patrol" and "evaluator_version" in proposed:
                raise invalid("巡检评分器版本由服务根据评测集固定。")
            proposed = VALIDATORS[kind](self.backend, proposed)
            row = {**proposed, "id": identity or uuid4().hex, "revision": (revision or 0) + 1,
                   "enabled": proposed.get("enabled", False), "updated_at": now_seconds()}
            db.execute("INSERT INTO configurations VALUES (?,?,?,?)", (kind, row["id"], row["revision"], encode(row)))
            return self.store.remember(db, action, key, digest, (200 if identity else 201, row))

    def sample(self, when):
        for policy in self.configurations("policy"):
            if not policy["enabled"]:
                continue
            filters = {key: value for key, value in policy["filters"].items() if key in DIMENSIONS}
            filters["agent_id"] = policy["agent_id"]
            try:
                traces = read_traces(self.traces, when - policy["lookback_hours"] * 3600, when, filters)
            except ApiError:
                LOGGER.warning("Online policy window unavailable for %s", policy["id"])
                continue
            accepted, eligible = [], 0
            groups = list(group_tasks(traces))
            durations = [row["duration"] for _, rows, _ in groups for row in rows if row["duration"] is not None]
            baseline = percentile(durations, .95) if len(durations) >= 20 else None
            for identity, rows, original in groups:
                matching = [row for row in rows if policy_matches(row, policy)]
                if not matching or any(
                    row["collection_status"] == "collecting"
                    and when - epoch(trace.get("updated_at") or trace["created_at"]) < COLLECTION_IDLE_SECONDS
                    for row, trace in zip(rows, original)
                ):
                    continue
                anomalies = [row for row in matching if row["status"] in {"error", "timeout", "cancelled"}
                             or row["collection_status"] in {"partial", "collecting"}
                             or (baseline is not None and row["duration"] is not None and row["duration"] > baseline)]
                if policy["mode"] == "anomaly" and not anomalies:
                    continue
                eligible += 1
                draw = int(fingerprint([identity, policy["id"], policy["revision"]])[:16], 16) / 2**64
                if draw >= policy["ratio"]:
                    continue
                accepted.append((identity, rows, original))
            for identity, rows, original in accepted:
                frozen = snapshot(identity, rows, original)
                with self.store.connect(write=True) as db:
                    current = self.store.config(db, "policy", policy["id"])
                    if current["revision"] != policy["revision"]:
                        break
                    if not self.capacity(db, policy, when):
                        break
                    try:
                        self.enqueue(db, policy, frozen, when)
                    except ApiError:
                        LOGGER.warning("Online evidence exceeded snapshot limit for %s", identity)
            with self.store.connect(write=True) as db:
                dispatched = db.execute("""SELECT count(DISTINCT execution_id) FROM evaluations
                                          WHERE policy_id=? AND policy_revision=? AND manual=0 AND created>=?""",
                                        (policy["id"], policy["revision"], when - policy["lookback_hours"] * 3600)).fetchone()[0]
                db.execute("""INSERT INTO sampling_scans VALUES (?,?,?,?,?,?) ON CONFLICT(policy_id,revision)
                              DO UPDATE SET measured_at=excluded.measured_at,eligible=excluded.eligible,
                              selected=excluded.selected,dispatched=excluded.dispatched""",
                           (policy["id"], policy["revision"], when, eligible, len(accepted), dispatched))
        self.wakeup.set()

    @staticmethod
    def capacity(db, policy, when):
        hour, day = int(when // 3600) * 3600, int(when // 86400) * 86400
        count = db.execute("SELECT count(*) FROM evaluations WHERE state IN ('pending','running')").fetchone()[0]
        used = db.execute("""SELECT count(*) AS daily, count(*) FILTER (WHERE created>=?) AS hourly
                            FROM evaluations WHERE policy_id=? AND created>=?""", (hour, policy["id"], day)).fetchone()
        return count < MAX_PENDING and used["daily"] < policy["daily_limit"] and used["hourly"] < policy["hourly_limit"]

    @staticmethod
    def enqueue(db, policy, frozen, when, *, parent=None):
        encoded = encode(frozen)
        if len(encoded.encode()) > 512 * 1024:
            raise invalid("评测证据快照超过 512 KiB。")
        sid = fingerprint(frozen)
        version = policy["evaluator"]["version"]
        identity = uuid4().hex
        dedupe = fingerprint([frozen["online_execution_id"], policy["id"], policy["revision"], version, sid,
                              identity if parent else None])
        if db.execute("SELECT 1 FROM evaluations WHERE dedupe=?", (dedupe,)).fetchone():
            return None
        db.execute("INSERT INTO evidence_snapshots VALUES (?,?,?) ON CONFLICT(id) DO NOTHING", (sid, when, encoded))
        db.execute("""INSERT INTO evaluations
                   (id,execution_id,policy_id,policy_revision,evaluator_version,snapshot_id,dedupe,state,created,manual,parent_id)
                   VALUES (?,?,?,?,?,?,?,'pending',?,?,?)""",
                   (identity, frozen["online_execution_id"], policy["id"], policy["revision"], version, sid, dedupe,
                    when, int(parent is not None), parent))
        return identity

    def work_one(self):
        if self.inflight and not self.inflight.done():
            return False
        with self.store.connect(write=True) as db:
            job = db.execute("SELECT id FROM evaluations WHERE state='pending' ORDER BY created,id LIMIT 1").fetchone()
            if job is None:
                return False
            job = self.store.evaluation(db, job["id"])
            db.execute("UPDATE evaluations SET state='running',attempts=attempts+1 WHERE id=?", (job["id"],))
            policy = self.store.config(db, "policy", job["policy_id"], job["policy_revision"])
        frozen = json.loads(job["snapshot"])
        started = monotonic()
        state = "completed"
        self.inflight = self.executor.submit(scoring, frozen, policy["evaluator"], policy)
        try:
            result = self.inflight.result(timeout=policy["timeout_ms"] / 1000)
        except TimeoutError:
            self.inflight.cancel()
            state, result = "failed", {"error": "EVALUATION_TIMEOUT"}
        except Exception:
            state, result = ("pending" if job["attempts"] == 0 else "failed"), {"error": "EVALUATOR_FAILED"}
        elapsed = (monotonic() - started) * 1000
        completed = None if state == "pending" else now_seconds()
        with self.store.connect(write=True) as db:
            db.execute("UPDATE evaluations SET state=?,result=?,completed=?,duration_ms=? WHERE id=? AND state='running'",
                       (state, encode(result), completed, elapsed, job["id"]))
            if state == "completed" and ("unknown" in {x["status"] for x in result["rubric_results"]}):
                self.add_review(db, job["id"], "evidence_or_judge")
        if state == "completed" and policy["auto_candidate"] and result["quality"] in {"pass", "fail"}:
            try:
                self.candidate(job["id"], "auto-" + job["id"], {})
            except ApiError as exc:
                LOGGER.info("Online auto-candidate unavailable for %s: %s", job["id"], exc.body["error"]["code"])
        return True

    @staticmethod
    def add_review(db, identity, reason):
        current = db.execute("SELECT id FROM reviews WHERE evaluation_id=?", (identity,)).fetchone()
        review_id = current["id"] if current else uuid4().hex
        if not current:
            db.execute("INSERT INTO reviews VALUES (?,?,?,?)", (review_id, identity, now_seconds(), reason))
            db.execute("UPDATE evaluations SET review_id=? WHERE id=?", (review_id, identity))
        return {"review_id": review_id, "evaluation_id": identity, "status": "pending"}

    @staticmethod
    def review_progress(state, reason, rubric_results, reviewed):
        if reason in {"evidence_or_judge", "required_unknown"}:
            rubric_results = [check for check in rubric_results if check["status"] == "unknown"
                              and (reason != "required_unknown" or check["required"])]
        checks = [check["check_id"] for check in rubric_results]
        if state in {"failed", "cancelled"} or (state == "completed" and not checks):
            return "unavailable", checks
        if state == "completed" and set(checks) <= reviewed:
            return "reviewed", checks
        return "pending", checks

    def review_queue(self):
        reviewed = EvaluatorCenter(self.backend).reviewed_online_checks()
        with self.store.connect() as db:
            entries = db.execute("""SELECT r.id AS review_id,r.reason,r.created,
                                      e.id AS evaluation_id,e.evaluator_version,e.state,e.result
                                    FROM reviews r JOIN evaluations e ON e.id=r.evaluation_id
                                    ORDER BY r.created DESC,r.id""").fetchall()
        queue = []
        for row in entries:
            rubric_results = json.loads(row["result"] or "{}").get("rubric_results", [])
            status, checks = self.review_progress(row["state"], row["reason"], rubric_results,
                                                  reviewed.get(row["review_id"], set()))
            queue.append({"review_id": row["review_id"], "evaluation_id": row["evaluation_id"],
                          "evaluator_version": row["evaluator_version"], "reason": row["reason"],
                          "status": status, "check_ids": checks, "created_at": timestamp(row["created"])})
        return sorted(queue, key=lambda row: row["status"] != "pending")

    def review_detail(self, review_id):
        with self.store.connect() as db:
            review = db.execute("SELECT evaluation_id,reason FROM reviews WHERE id=?", (review_id,)).fetchone()
            if not review:
                raise missing("在线复核")
            job = self.store.evaluation(db, review["evaluation_id"])
            policy = self.store.config(db, "policy", job["policy_id"], job["policy_revision"])
        row = self.evaluation_view(job, detail=True)
        reviewed = EvaluatorCenter(self.backend).reviewed_online_checks().get(review_id, set())
        status, checks = self.review_progress(job["state"], review["reason"], row.get("rubric_results", []), reviewed)
        return {**row, "case_id": policy["evaluator"]["case_id"], "reason": review["reason"],
                "review_status": status, "review_check_ids": checks, "reviewed_check_ids": sorted(reviewed)}

    def change_evaluation(self, identity, action, key, payload):
        optional = {"review": ("reason",), "rescore": ("policy_revision",)}
        fields(payload, (), optional.get(action, ()))
        if "policy_revision" in payload and (type(payload["policy_revision"]) is not int or payload["policy_revision"] < 1):
            raise invalid("policy_revision 须为正整数。")
        namespace = "evaluation:" + identity + ":" + action
        digest = fingerprint(payload)
        with self.store.connect(write=True) as db:
            previous = self.store.receipt(db, namespace, key, digest)
            if previous:
                return previous
            job = self.store.evaluation(db, identity)
            when = now_seconds()
            if action == "cancel":
                if job["state"] != "pending":
                    raise conflict("ONLINE_NOT_PENDING", "只有待运行的评测可以取消。")
                db.execute("UPDATE evaluations SET state='cancelled',completed=? WHERE id=?", (when, identity))
                result = (200, {"evaluation_id": identity, "status": "cancelled"})
            elif action == "review":
                reason = payload.get("reason", "manual")
                if reason not in ("manual", "feedback_conflict", "evidence_or_judge", "required_unknown"):
                    raise invalid("人工复核原因无效。")
                result = (202, self.add_review(db, identity, reason))
            else:
                if job["state"] not in {"completed", "failed", "cancelled"}:
                    raise conflict("ONLINE_NOT_FINISHED", "等当前评测结束后再重评分。")
                policy = self.store.config(db, "policy", job["policy_id"], job["policy_revision"])
                revision = payload.get("policy_revision", job["policy_revision"])
                if revision != job["policy_revision"]:
                    proposed = self.store.config(db, "policy", job["policy_id"], revision)
                    if not same_rescore_scope(policy, proposed):
                        raise conflict("RESCORE_SCOPE_CHANGED", "重评分须使用同一个 Agent、测试集和 Case。")
                    policy = proposed
                if not self.capacity(db, policy, when):
                    raise ApiError(429, "ONLINE_QUOTA", "评测资源额度已满。")
                new = self.enqueue(db, policy, json.loads(job["snapshot"]), when, parent=identity)
                result = (202, {"evaluation_id": new, "status": "pending"})
            response = self.store.remember(db, namespace, key, digest, result)
        self.wakeup.set()
        return response

    def alert_candidate(self, identity, key, payload):
        fields(payload, ("agent_id", "trace_id"))
        alert = self.alert(identity)
        if not any(ref.get("agent_id") == payload["agent_id"] and ref.get("trace_id") == payload["trace_id"]
                   for ref in alert["evidence_refs"]):
            raise missing("异常样本")
        if self.traces is None:
            raise missing("Trace")
        trace = self.traces.read((payload["agent_id"], payload["trace_id"]))
        trace["spans"] = [span for span in trace["spans"] if span.get("source") in ("sdk", "import")]
        row = trace_stats(trace)
        frozen = snapshot(row["online_execution_id"], [row], [trace])
        reference = "online-alert:" + identity + ":" + fingerprint(payload)[:24]
        return self.save_candidate(reference, frozen, "bad", {"quality": None, "rubric_results": []}, key, payload)

    def save_candidate(self, reference, frozen, case_type, result_data, key, payload):
        center = getattr(self.backend, "case_center", None)
        if center is None:
            raise ApiError(503, "CASE_CENTER_REQUIRED", "Case 中心候选池暂不可用。")
        with self.backend.lock:
            self.backend.ensure_open()
            with self.store.connect() as db:
                previous = self.store.receipt(db, reference, key, fingerprint(payload))
                if previous:
                    return previous
            current = next((row for row in center.candidates.values()
                            if row["source"].get("description") == reference), None)
            if current:
                code, result = 200, center.candidate_detail(current["id"])
            else:
                record = frozen["record"]
                draft_id = fingerprint(reference)[:24]
                code, result = center.add_candidate({
                    "source": "online",
                    "case": {"case_id": "online-" + draft_id, "case_version": "1", "title": "在线样本 " + draft_id[:8],
                             "input": record.get("input"), "case_type": case_type, "expected": {}, "checks": []},
                    "reference": {"trace_id": frozen["trace_refs"][0]["trace_id"], "description": reference},
                    "evidence": {**record, "trace": frozen["trace_refs"],
                                 "case_status": result_data["quality"], "checks": result_data["rubric_results"],
                                 "failure_reason": {"online_execution_id": frozen["online_execution_id"],
                                                    "agent_id": frozen["agent_id"], "agent_version": frozen["agent_version"],
                                                    "evidence_status": frozen["evidence_status"], "source": reference}}})
            with self.store.connect(write=True) as db:
                return self.store.remember(db, reference, key, fingerprint(payload), (code, result))

    def candidate(self, identity, key, payload):
        fields(payload, (), ("case_type",))
        case_type = payload.get("case_type")
        if case_type not in (None, "good", "bad", "challenge"):
            raise invalid("请选择有效的 Case 类型。")
        with self.store.connect() as db:
            job = self.store.evaluation(db, identity)
        if job["state"] != "completed":
            raise conflict("ONLINE_NOT_EVALUATED", "评测完成后可加入候选池。")
        frozen = json.loads(job["snapshot"])
        result_data = json.loads(job["result"])
        case_type = case_type or {"pass": "good", "fail": "bad"}.get(result_data["quality"], "challenge")
        response = self.save_candidate("online-evaluation:" + identity, frozen, case_type, result_data, key, payload)
        with self.store.connect(write=True) as db:
            db.execute("UPDATE evaluations SET candidate_id=? WHERE id=?", (response[1]["id"], identity))
        return response

    @staticmethod
    def evaluation_view(job, detail=False):
        frozen = json.loads(job["snapshot"])
        result = json.loads(job["result"] or "{}")
        view = {**{key: frozen[key] for key in ("agent_id", "agent_version", "task_type", "environment_id",
                                                "evidence_status", "trace_refs", "execution_status")},
                "evaluation_id": job["id"], "status": job["state"], "online_execution_id": job["execution_id"],
                "evaluator_version": job["evaluator_version"], "policy_id": job["policy_id"],
                "policy_revision": job["policy_revision"], "evidence_snapshot_id": job["snapshot_id"],
                "source": "manual" if job["manual"] else result.get("sampling_mode"),
                "parent_id": job["parent_id"], "quality": result.get("quality"), "review_id": job["review_id"],
                "created_at": timestamp(job["created"]), "completed_at": timestamp(job["completed"]) if job["completed"] else None,
                "candidate_id": job["candidate_id"], "duration_ms": job["duration_ms"], "error": result.get("error")}
        return {**view, "evidence": frozen, **result, "attempts": job["attempts"]} if detail else view

    def evaluation(self, identity):
        with self.store.connect() as db:
            job = self.store.evaluation(db, identity)
            row = self.evaluation_view(job, detail=True)
            review = db.execute("SELECT reason FROM reviews WHERE id=?", (job["review_id"],)).fetchone() if job["review_id"] else None
            if job["state"] in {"completed", "failed", "cancelled"}:
                latest = self.store.config(db, "policy", job["policy_id"])
                if latest["revision"] != job["policy_revision"]:
                    original = self.store.config(db, "policy", job["policy_id"], job["policy_revision"])
                    if same_rescore_scope(original, latest):
                        row["rescore_policy_revision"] = latest["revision"]
        if review:
            reviewed = EvaluatorCenter(self.backend).reviewed_online_checks().get(job["review_id"], set())
            row["review_status"], _ = self.review_progress(job["state"], review["reason"],
                                                           row.get("rubric_results", []), reviewed)
        return row

    def evaluations(self, options, *, detail=False, offset=0, limit=100):
        start, end, filters = self.window(options)
        allowed = {"agent_id", "agent_version", "environment_id", "task_type"}
        if set(filters) - allowed:
            raise invalid("此评测列表不支持 Span 过滤。")
        clauses = ["e.created>=?", "e.created<?"]
        arguments = [start, end]
        json_text = self.store.json_text
        for key, value in filters.items():
            clauses.append(f"{json_text('s.body', key)}=?")
            arguments.append(value)
        for key, col in (("policy_id", "e.policy_id"), ("status", "e.state"), ("source", json_text("e.result", "sampling_mode"))):
            if key in options:
                if key == "source":
                    clauses.append("(CASE WHEN e.manual=1 THEN 'manual' ELSE " + col + " END)=?")
                else:
                    clauses.append(col + "=?")
                arguments.append(options[key])
        source = " FROM evaluations e JOIN evidence_snapshots s ON s.id=e.snapshot_id WHERE " + " AND ".join(clauses)
        with self.store.connect() as db:
            total = db.execute("SELECT count(*)" + source, arguments).fetchone()[0]
            if detail and total > 20000:
                raise invalid("请缩小评测统计的时间范围。")
            review_reason = ",(SELECT r.reason FROM reviews r WHERE r.id=e.review_id) AS review_reason" if detail else ""
            jobs = db.execute("SELECT e.*,s.body AS snapshot" + review_reason + source + " ORDER BY e.created DESC,e.id LIMIT ? OFFSET ?",
                              (*arguments, limit, offset)).fetchall()
        rows = [self.evaluation_view(job, detail=detail) for job in jobs]
        if detail:
            reviewed = EvaluatorCenter(self.backend).reviewed_online_checks()
            for row, job in zip(rows, jobs):
                if job["review_id"] and job["review_reason"]:
                    row["review_status"], _ = self.review_progress(
                        job["state"], job["review_reason"], row.get("rubric_results", []),
                        reviewed.get(job["review_id"], set()))
        return rows, total

    def summaries(self, options):
        rows, total = self.evaluations(options, detail=True, limit=20000)
        complete = [row for row in rows if row["status"] == "completed"]
        checks = defaultdict(Counter)
        groups = defaultdict(list)
        per_agent = defaultdict(list)
        trend = defaultdict(list)
        for row in complete:
            groups[(row["policy_id"], row["policy_revision"], row["source"])].append(row)
            per_agent[(row["agent_id"], row["agent_version"])].append(row)
            trend[row["created_at"][:13] + ":00:00Z"].append(row)
            for check in row["rubric_results"]:
                checks[check["check_id"]][check["status"]] += 1

        def quality(group):
            counts = distribution(row["quality"] for row in group)
            return {**rates(counts), "statuses": counts, "count": len(group),
                    "fail_rate": rate(counts["fail"], counts["pass"] + counts["fail"]),
                    "unknown_rate": rate(counts["unknown"], len(group)),
                    "required_pass_rate": rates(distribution(row["required_status"] for row in group))["pass_rate"]}

        overall = quality(complete)
        if len(groups) != 1:
            for name in ("pass_rate", "fail_rate", "required_pass_rate"):
                overall[name] = None
        with self.store.connect() as db:
            scans = { (row["policy_id"], row["revision"]): dict(row) for row in db.execute("SELECT * FROM sampling_scans") }
        return {**overall, "sampled": total, "evaluated": len(complete), "eligible_population": None,
                "sampling_coverage": None, "pending_review": sum(row.get("review_status") == "pending" for row in rows),
                "bad_candidates": sum(row["quality"] == "fail" and bool(row["candidate_id"]) for row in rows),
                "groups": [{"policy_id": key[0], "policy_revision": key[1], "source": key[2],
                            "latest_scan": scans.get(key[:2]) if key[2] != "manual" else None, **quality(group)}
                           for key, group in groups.items()],
                "agents": [{"agent_id": key[0], "agent_version": key[1], **quality(group)}
                           for key, group in per_agent.items()],
                "series": [{"time": key, **quality(trend[key])} for key in sorted(trend)],
                "rubrics": sorted(({"id": key, "statuses": counts, **rates(Counter(counts))}
                                   for key, counts in checks.items()), key=lambda item: -item["statuses"].get("fail", 0))}

    def cleanup(self, when):
        cutoff = when - self.retention * 86400
        with self.store.connect(write=True) as db:
            db.execute("DELETE FROM evaluations WHERE completed<? AND candidate_id IS NULL AND review_id IS NULL", (cutoff,))
            db.execute("""DELETE FROM evidence_snapshots WHERE created<?
                          AND NOT EXISTS (SELECT 1 FROM evaluations WHERE snapshot_id=evidence_snapshots.id)""", (cutoff,))

    def schedule_loop(self):
        next_cleanup = 0
        while not self.stop.is_set():
            when = now_seconds()
            for task in (self.sample, self.check_rules, self.run_patrols):
                try:
                    task(when)
                except Exception as exc:
                    LOGGER.error("Online %s failed: %s", task.__name__, type(exc).__name__)
            if when >= next_cleanup:
                try:
                    self.cleanup(when)
                except Exception as exc:
                    LOGGER.error("Online cleanup failed: %s", type(exc).__name__)
                    next_cleanup = when + 60
                else:
                    next_cleanup = when + 3600
            self.stop.wait(5)

    def worker_loop(self):
        while not self.stop.is_set():
            try:
                if self.work_one():
                    continue
            except Exception as exc:
                LOGGER.error("Online worker failed: %s", type(exc).__name__)
            self.wakeup.wait(1)
            self.wakeup.clear()
