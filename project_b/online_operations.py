"""Deterministic alert evaluation and scheduling through the existing execution center."""

from collections import defaultdict
import json
from operator import ge, gt, le, lt
from uuid import uuid4

from .online_metrics import (DIMENSIONS, OBSERVED, epoch, evidence_ref, health, now_seconds, rate,
                             read_traces, timestamp, trace_stats)
from .online_storage import encode
from .service import fields, fingerprint
from .store import ApiError, conflict, missing

COMPARE = {"lt": lt, "lte": le, "gt": gt, "gte": ge}
ACTIVE_ALERTS = {"pending", "acknowledged"}


class OnlineOperations:
    def alerts(self, *, start=None, end=None, filters=None):
        with self.store.connect() as db:
            rows = db.execute("""SELECT body FROM alerts WHERE (? IS NULL OR triggered>=?) AND (? IS NULL OR triggered<?)
                                 ORDER BY triggered DESC""", (start, start, end, end))
            decoded = [json.loads(item[0]) for item in rows]
            return [row for row in decoded if all(row.get(key) == value for key, value in (filters or {}).items())]

    def alert(self, identity):
        with self.store.connect() as db:
            return self.store.alert(db, identity)

    def update_alert(self, identity, action, key, payload):
        fields(payload, (), ())
        when = now_seconds()
        namespace = "alert:" + identity + ":" + action
        digest = fingerprint(payload)
        with self.store.connect(write=True) as db:
            previous = self.store.receipt(db, namespace, key, digest)
            if previous:
                return previous
            event = self.store.alert(db, identity)
            if action == "acknowledge" and event["status"] not in ACTIVE_ALERTS:
                raise conflict("ALERT_NOT_ACTIVE", "只有仍在处理中的异常可确认。")
            value = "acknowledged" if action == "acknowledge" else "closed"
            if event["status"] != value:
                event.update(status=value, history=[*event["history"][-49:], {"action": value, "time": when}])
                self.store.save_alert(db, event, event["target"], when)
            return self.store.remember(db, namespace, key, digest, (200, event))

    @staticmethod
    def rule_value(rule, rows, interval):
        metric = rule["metric"]
        if metric == "trace_complete_rate":
            return rate(sum(row["collection_status"] in OBSERVED for row in rows), len(rows)), len(rows)
        if metric == "exception_count":
            return sum(row["exception"] == rule["filters"]["exception"] for row in rows), len(rows)
        if metric == "tool_failure_rate":
            rows = [part for row in rows for part in row["parts"]
                    if part["kind"] == "tool" and part["name"] == rule["filters"]["tool"]]
        metrics = health(rows, interval)
        if metric == "cost" and metrics["currency"] != rule["filters"]["currency"]:
            return None, 0
        measure = metrics[{"agent_failure_rate": "failure_rate", "tool_failure_rate": "failure_rate"}.get(metric, metric)]
        return measure["value"], measure["valid"]

    def check_rules(self, when):
        for rule in self.configurations("rule"):
            if not rule["enabled"]:
                continue
            seconds = rule["window_minutes"] * 60
            bucket = int(when // seconds)
            end = bucket * seconds
            start = end - seconds
            filters = {key: value for key, value in rule["filters"].items() if key in DIMENSIONS}
            groups = defaultdict(list)
            if rule["metric"] == "required_pass_rate":
                options = {**filters, "policy_id": rule["filters"]["policy_id"], "status": "completed",
                           "start": timestamp(start), "end": timestamp(end)}
                jobs, _ = self.evaluations(options, detail=True, limit=20000)
                for job in jobs:
                    # Keep distinct sampling revisions and exclude explicit rescoring.
                    if job["source"] != "manual":
                        groups[(job["agent_id"], job["agent_version"], job["policy_revision"])].append(job)
            else:
                try:
                    traces = read_traces(self.traces, start, end, filters)
                except ApiError:
                    continue
                for trace in traces:
                    row = trace_stats(trace)
                    groups[(row["agent_id"], row["agent_version"], None)].append(row)
            for target, rows in groups.items():
                if rule["metric"] == "required_pass_rate":
                    decided = [row for row in rows if row["required_status"] in {"pass", "fail"}]
                    value, samples = rate(sum(row["required_status"] == "pass" for row in decided), len(decided)), len(decided)
                    refs = [ref for row in decided for ref in row["trace_refs"]]
                else:
                    value, samples = self.rule_value(rule, rows, seconds)
                    if rule["metric"] == "tool_failure_rate":
                        refs = [evidence_ref(row, part["span_id"], part["source"]) for row in rows for part in row["parts"]
                                if part["kind"] == "tool" and part["name"] == rule["filters"]["tool"]]
                    else:
                        refs = [evidence_ref(row) for row in rows]
                self.observation(rule, target, when, bucket, value, samples, refs[-20:])

    def observation(self, rule, target, when, bucket, value, samples, refs):
        identity = encode(target)
        with self.store.connect(write=True) as db:
            current = self.store.config(db, "rule", rule["id"])
            if current["revision"] != rule["revision"]:
                return
            prior = db.execute("SELECT * FROM observations WHERE rule_id=? AND target=?",
                               (rule["id"], identity)).fetchone()
            if prior and prior["revision"] == rule["revision"] and prior["bucket"] >= bucket:
                return
            streak = prior["consecutive"] if prior and (prior["revision"], prior["bucket"]) == (
                rule["revision"], bucket - 1) else 0
            known = value is not None and samples >= rule["minimum_samples"]
            crossed = known and COMPARE[rule["operator"]](value, rule["threshold"])
            streak = streak + 1 if crossed else 0
            db.execute("""INSERT INTO observations VALUES (?,?,?,?,?) ON CONFLICT(rule_id,target) DO UPDATE SET
                          revision=excluded.revision,bucket=excluded.bucket,consecutive=excluded.consecutive""",
                       (rule["id"], identity, rule["revision"], bucket, streak))
            if known and (not crossed or streak >= rule["consecutive"]):
                self.signal(db, rule, target, when, crossed, value, samples, refs)

    def signal(self, db, rule, target, when, crossed, value, samples, refs):
        identity = encode(target)
        match = db.execute("""SELECT * FROM alerts WHERE rule_id=? AND target=? AND status IN ('pending','acknowledged')
                             ORDER BY triggered DESC LIMIT 1""", (rule["id"], identity)).fetchone()
        if match:
            event = json.loads(match["body"])
            event.update(actual_value=value, sample_count=samples)
            if crossed:
                event.update(evidence_refs=refs, last_detected_at=when)
            else:
                event.update(status="recovered", recovered_at=when,
                             history=[*event["history"][-49:], {"action": "recovered", "time": when}])
            self.store.save_alert(db, event, identity, when)
        elif crossed:
            last = db.execute("SELECT max(updated) FROM alerts WHERE rule_id=? AND target=?",
                              (rule["id"], identity)).fetchone()[0]
            if last is not None and when - last < rule["cooldown_minutes"] * 60:
                return
            event = {"alert_id": uuid4().hex, "rule_id": rule["id"], "rule_revision": rule["revision"],
                     "name": rule["name"], "target": identity, "agent_id": target[0], "agent_version": target[1],
                     "metric": rule["metric"], "threshold": rule["threshold"], "actual_value": value, "trigger_value": value,
                     "sample_count": samples, "severity": rule["severity"], "status": "pending",
                     "triggered_at": when, "last_detected_at": when, "recovered_at": None, "evidence_refs": refs,
                     "history": [{"action": "pending", "time": when}]}
            self.store.save_alert(db, event, identity, when)

    def patrols(self):
        with self.store.connect() as db:
            plans = self.store.configs(db, "patrol")
            for plan in plans:
                last = db.execute("SELECT body FROM patrol_executions WHERE plan_id=? ORDER BY scheduled DESC LIMIT 1",
                                  (plan["id"],)).fetchone()
                interval = plan["interval_minutes"] * 60
                now = now_seconds()
                elapsed = max(0, now - plan["updated_at"])
                plan.update(last_execution=json.loads(last[0]) if last else None,
                            next_execution=plan["updated_at"] + (int(elapsed // interval) + 1) * interval
                            if plan["enabled"] else None)
            return plans

    def patrol_history(self, identity):
        with self.store.connect() as db:
            self.store.config(db, "patrol", identity)
            return [json.loads(row[0]) for row in db.execute(
                "SELECT body FROM patrol_executions WHERE plan_id=? ORDER BY scheduled DESC", (identity,))]

    @staticmethod
    def queue_patrol(db, plan, slot, when):
        existing = db.execute("SELECT body FROM patrol_executions WHERE plan_id=? AND slot=?",
                              (plan["id"], slot)).fetchone()
        if existing:
            return json.loads(existing[0])
        row = {"patrol_execution_id": uuid4().hex, "plan_id": plan["id"], "plan_revision": plan["revision"],
               "scheduled_at": when, "status": "pending", "run_id": None, "report_url": None,
               "evaluator_version": plan["evaluator_version"], "traffic_source": "patrol"}
        db.execute("INSERT INTO patrol_executions VALUES (?,?,?,?,?,'pending',NULL,?)",
                   (row["patrol_execution_id"], plan["id"], plan["revision"], slot, when, encode(row)))
        return row

    def trigger_patrol(self, identity, key, payload):
        fields(payload, (), ())
        with self.store.connect(write=True) as db:
            plan = self.store.config(db, "patrol", identity)
            action = "patrol:" + identity
            digest = fingerprint(payload)
            previous = self.store.receipt(db, action, key, digest)
            if previous:
                return previous
            if db.execute("""SELECT 1 FROM patrol_executions WHERE plan_id=? AND state IN ('pending','running')""",
                          (identity,)).fetchone():
                raise conflict("PATROL_BUSY", "此计划已有待执行或运行中的巡检。")
            row = self.queue_patrol(db, plan, "manual:" + key, now_seconds())
            return self.store.remember(db, action, key, digest, (202, row))

    def run_patrols(self, when):
        with self.store.connect(write=True) as db:
            for plan in self.store.configs(db, "patrol"):
                if not plan["enabled"]:
                    continue
                interval = plan["interval_minutes"] * 60
                slot = int((when - plan["updated_at"]) // interval)
                active = db.execute("""SELECT 1 FROM patrol_executions WHERE plan_id=? AND state IN ('pending','running')""",
                                    (plan["id"],)).fetchone()
                if slot > 0 and not active:
                    self.queue_patrol(db, plan, f"{plan['revision']}:{slot}", plan["updated_at"] + slot * interval)
            jobs = [(json.loads(job["body"]), self.store.config(db, "patrol", job["plan_id"], job["revision"]))
                    for job in db.execute("""SELECT * FROM patrol_executions WHERE state IN ('pending','running')
                                            ORDER BY scheduled LIMIT 100""")]
        for job, plan in jobs:
            if job["status"] == "pending":
                self.dispatch_patrol(job, plan)
            else:
                self.finish_patrol(job, plan, when)

    def dispatch_patrol(self, job, plan):
        request = {"mode": "external_http", "agent_id": plan["agent_id"], "agent_config_version": plan["agent_version"],
                   "suite_id": plan["suite_id"], "suite_version": plan["suite_version"], "judge_profile": "off"}
        try:
            _, receipt = self.backend.start(request, "online-patrol:" + job["patrol_execution_id"],
                                            published_only=True, traffic_source="patrol")
            job.update(status="running", run_id=receipt["run_id"])
        except ApiError as exc:
            code = exc.body["error"]["code"]
            if code == "RUN_BUSY":
                return
            job.update(status="failed", error=code)
        with self.store.connect(write=True) as db:
            self.save_patrol(db, job)

    @staticmethod
    def save_patrol(db, job):
        db.execute("UPDATE patrol_executions SET state=?,run_id=?,body=? WHERE id=?",
                   (job["status"], job["run_id"], encode(job), job["patrol_execution_id"]))

    def finish_patrol(self, job, plan, when):
        with self.backend.lock:
            status = self.backend.run_status(job["run_id"])
        if status["status"] not in {"completed", "failed"}:
            return
        job["status"] = status["status"]
        start = epoch(status["started_at"]) if status.get("started_at") else None
        finish = epoch(status["finished_at"]) if status.get("finished_at") else when
        overtime = start is not None and finish - start > plan["timeout_seconds"]
        value = None
        if status["status"] == "completed":
            report = self.backend.report(job["run_id"])
            counts = report["summary"]["cases"]
            count = sum(counts.get(key, 0) for key in ("pass", "fail", "unknown"))
            value = rate(counts.get("pass", 0), count)
            job.update(report_url="/api/v1/runs/" + job["run_id"] + "/report?format=html", pass_rate=value)
        if overtime:
            job.update(status="failed", error="PATROL_TIMEOUT")
        with self.store.connect(write=True) as db:
            self.save_patrol(db, job)
            if value is not None or job["status"] == "failed":
                rule = {**plan, "id": "patrol:" + plan["id"], "metric": "patrol_pass_rate",
                        "severity": "warning", "cooldown_minutes": 0}
                target = (plan["agent_id"], plan["agent_version"], None)
                self.signal(db, rule, target, when, job["status"] == "failed" or value < plan["threshold"],
                            value, 1, [{"run_id": job["run_id"]}])
