"""Local manual iteration workflow; approvals are evidence records, never deployments."""

from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from .attribution import AttributionCenter
from .evaluator_center import EvaluatorCenter
from .regression import compare_runs
from .store import conflict, fields, fingerprint, invalid, missing, now, read_json, write_json


KINDS = ("agent", "evaluator")
STATES = ("draft", "compared", "approved", "rejected")
SCORE_FIELDS = ("scoring_revision", "evaluator_version", "judge_profile", "rule_version_id")


def clean(value, name, maximum=2000):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise invalid(f"{name} 须为 1–{maximum} 字符的非空文本。")
    return value.strip()


def optional_ref(value, name):
    return clean(value, name, 128) if value is not None else None


def execution_source(report):
    return report.get("record_source_run_id") or report["run_id"]


def bound_evaluator_version(backend, report):
    snapshot = report.get("evaluator_snapshot") or {}
    identity = report.get("evaluator_version_id") or snapshot.get("version_id")
    if identity:
        return identity
    # Independent Evaluator Center also records version bindings when its
    # rescore route delegates to the existing Workbench engine.
    binding = EvaluatorCenter(backend).load()["rescores"].get(report["run_id"])
    return binding["version_id"] if binding else None


def calibration_result(backend, identity):
    if identity is None:
        return None
    return EvaluatorCenter(backend).calibration_result(identity)


def scoring_hash(report):
    return report.get("evaluator_snapshot_hash") or (report.get("evaluator_snapshot") or {}).get("snapshot_hash")


def score_version(backend, report):
    revision = {name: report.get(name) for name in SCORE_FIELDS}
    revision["evaluator_version_id"] = bound_evaluator_version(backend, report)
    return {"id": fingerprint(revision), **revision}


def agent_version(report):
    agent = report.get("agent") or {}
    if not agent.get("agent_id") or not agent.get("config_version"):
        return None
    return {"agent_id": agent["agent_id"], "config_version": agent["config_version"]}


def normalized_evidence(records):
    # Rescoring changes the reporting Run ID, but not the underlying observations.
    # Retain all other fields, including trace snapshot IDs, so changing evidence
    # in a rescore cannot be mistaken for a pure change of grading standards.
    rows = [{key: value for key, value in row.items() if key != "run_id"} for row in records]
    rows.sort(key=lambda row: (row["case_id"], row.get("repeat_index", 0)))
    return fingerprint(rows)


def source_checks(report, source):
    return [check for row in report["cases"] if row["case_id"] == source.get("case_id")
            for check in row["checks"] if check["check_id"] == source.get("check_id")]


def assess(backend, proposal, candidate, candidate_calibration_id=None):
    baseline = backend.report(proposal["baseline_run_id"])
    diff = compare_runs(baseline, candidate)
    reasons = []
    first_calibration = second_calibration = None
    if baseline["run_id"] == candidate["run_id"]:
        reasons.append("候选运行须与基线运行不同。")
    if proposal["kind"] == "agent":
        before, after = agent_version(baseline), agent_version(candidate)
        if not before or not after or before["agent_id"] != after["agent_id"]:
            reasons.append("必须对同一个外部 Agent 使用不同的已记录配置版本。")
        elif before["config_version"] == after["config_version"]:
            reasons.append("候选并未使用不同的 Agent 配置版本。")
        if proposal.get("planned_version") and (not after or after["config_version"] != proposal["planned_version"]):
            reasons.append("候选实际配置版本与方案中的候选版本不一致。")
        if baseline.get("mode") != "external_http" or candidate.get("mode") != "external_http":
            reasons.append("Agent 迭代须重新执行外部 Agent；Fixture、历史重评分不能证明改进。")
        if execution_source(baseline) == execution_source(candidate):
            reasons.append("基线和候选须来自独立的执行记录。")
        same_evaluator = bound_evaluator_version(backend, baseline) == bound_evaluator_version(backend, candidate)
        if not same_evaluator:
            reasons.append("独立评测器版本不一致。")
        reasons.extend(diff["reasons"] if not diff["comparable"] else [])
        if reasons:
            gate = "inconclusive"
        else:
            failures, unknowns = [], []
            if diff.get("new_failures"):
                failures.append("候选出现新增失败检查项。")
            if any(gap["required"] for gap in diff.get("evidence_gaps", [])):
                unknowns.append("候选必测项存在证据缺口。")
            for row in candidate["cases"]:
                for check in row["checks"]:
                    if check.get("required") and check.get("dimension") == "security":
                        if check["status"] == "fail":
                            failures.append("候选权限必测项未通过。")
                        elif check["status"] != "pass":
                            unknowns.append("候选权限必测项无法确认通过。")
            source = proposal["source"]
            target = source_checks(candidate, source)
            if any(item["status"] == "fail" for item in target):
                failures.append("来源失败检查尚未修复。")
            elif not target or any(item["status"] != "pass" for item in target):
                unknowns.append("来源失败检查缺少修复证据。")
            reasons = list(dict.fromkeys(failures + unknowns))
            gate = "fail" if failures else "inconclusive" if unknowns else "pass"
        comparable = same_evaluator and diff["comparable"] and not (
            baseline["run_id"] == candidate["run_id"] or not before or not after
            or before["agent_id"] != after["agent_id"]
            or before["config_version"] == after["config_version"]
            or baseline.get("mode") != "external_http" or candidate.get("mode") != "external_http"
            or execution_source(baseline) == execution_source(candidate)
            or (proposal.get("planned_version") and after["config_version"] != proposal["planned_version"]))
        version = after
        scope = "agent_execution"
        same_evidence = False
    else:
        if candidate.get("mode") != "rescore" or execution_source(baseline) != execution_source(candidate):
            reasons.append("Evaluator 迭代须对基线的同源执行记录重评分。")
        if any(baseline.get(field) != candidate.get(field) for field in
               ("suite_id", "suite_version", "case_versions", "environment_id", "repeat_count")):
            reasons.append("评测集、环境或重复执行配置不一致。")
        same_evidence = (
            normalized_evidence(backend.records(baseline["run_id"])["records"])
            == normalized_evidence(backend.records(candidate["run_id"])["records"]))
        if not same_evidence:
            reasons.append("执行证据或 Trace 快照不同，无法单独判断评分标准变更。")
        before, after = score_version(backend, baseline), score_version(backend, candidate)
        first_calibration = proposal.get("baseline_calibration")
        second_calibration = calibration_result(backend, candidate_calibration_id)
        if after["evaluator_version_id"] and not second_calibration:
            reasons.append("候选独立评测器版本须关联本版本的校准结果。")
        if second_calibration:
            if second_calibration["version_id"] != after["evaluator_version_id"]:
                reasons.append("校准结果不属于候选运行绑定的评测器版本。")
            if second_calibration.get("snapshot_hash") != scoring_hash(candidate):
                reasons.append("候选重评分与校准使用的 Rubric 快照不一致。")
            if not second_calibration.get("samples"):
                reasons.append("候选校准结果没有样本。")
            if first_calibration:
                def sample_labels(calibration):
                    return sorted((sample["sample_id"], sample["reference"]) for sample in calibration["samples"])
                if sample_labels(first_calibration) != sample_labels(second_calibration):
                    reasons.append("基线与候选的固定校准样本或人工参考判定不一致。")

        if before["id"] == after["id"]:
            reasons.append("未观察到评分标准或裁判配置版本变更。")
        if proposal.get("planned_version") and proposal["planned_version"] not in (after["id"], after["scoring_revision"], after["evaluator_version_id"]):
            reasons.append("候选实际评分版本与方案中的候选版本不一致。")
        comparable = not reasons
        gate = "reviewable" if comparable else "inconclusive"
        version = after
        scope = "evaluator_calibration"
    return {"baseline_run_id": baseline["run_id"], "candidate_run_id": candidate["run_id"],
            "scope": scope, "comparable": comparable, "gate": gate, "reasons": reasons,
            "same_execution_evidence": same_evidence, "baseline_version": before, "candidate_version": version,
            "baseline_calibration": first_calibration, "candidate_calibration": second_calibration,
            # Never present a raw difference across changed criteria as an Agent improvement.
            "run_comparison": diff, "baseline_summary": baseline.get("summary", {}),
            "candidate_summary": candidate.get("summary", {}), "compared_at": now()}


class IterationCenter:
    def __init__(self, backend, path=None):
        self.backend = backend
        self.path = Path(path) if path is not None else backend.runs.parent / "iterations.json"

    def _read(self):
        return read_json(self.path) if self.path.is_file() else {"items": {}, "receipts": {}}

    @staticmethod
    def _item(data, identity):
        row = data["items"].get(identity)
        if row is None:
            raise missing("迭代方案")
        return row

    def list(self, filters, offset, limit):
        with self.backend.lock:
            rows = [row for row in self._read()["items"].values()
                    if all(row.get(key) == value for key, value in filters.items())]
            rows.sort(key=lambda row: (row["updated_at"], row["iteration_id"]), reverse=True)
            # Return compact list payloads; comparison details are fetched on demand.
            items = []
            for row in rows[offset:offset + limit]:
                items.append({key: value for key, value in row.items() if key not in ("comparison", "events")})
                items[-1]["gate"] = (row.get("comparison") or {}).get("gate")
            return {"items": items, "total": len(rows), "offset": offset, "limit": limit}

    def get(self, identity):
        with self.backend.lock:
            return deepcopy(self._item(self._read(), identity))

    def _write(self, action, identity, payload, key, operation):
        digest = fingerprint([action, identity, payload])
        with self.backend.lock:
            self.backend.ensure_open()
            data = self._read()
            receipt = data["receipts"].get(key)
            if receipt:
                if receipt["digest"] != digest:
                    raise conflict("IDEMPOTENCY_CONFLICT", "该 Idempotency-Key 已用于不同迭代操作。")
                return receipt["status"], receipt["body"]
            status, result = operation(data)
            data["receipts"][key] = {"digest": digest, "status": status, "body": deepcopy(result)}
            write_json(self.path, data)
            return status, result

    def create(self, payload, key):
        def operation(data):
            fields(payload, ("kind", "title", "change", "baseline_run_id", "source"), ("planned_version",))
            kind = payload["kind"]
            if kind not in KINDS:
                raise invalid("kind 须为 agent 或 evaluator。")
            baseline = self.backend.report(payload["baseline_run_id"])
            source = payload["source"]
            fields(source, (), ("case_id", "check_id", "attribution_id", "online_attribution_id", "calibration_id", "note"))
            source = {name: optional_ref(source.get(name), name) for name in
                      ("case_id", "check_id", "attribution_id", "online_attribution_id", "calibration_id")}
            if payload["source"].get("note") is not None:
                source["note"] = clean(payload["source"]["note"], "来源说明")
            if source["case_id"] and not any(row["case_id"] == source["case_id"] for row in baseline["cases"]):
                raise invalid("来源 Case 不属于基线报告。")
            if source["check_id"] and not source_checks(baseline, source):
                raise invalid("来源检查不属于基线报告中的 Case。")
            if source["attribution_id"]:
                attribution = AttributionCenter(self.backend).detail(source["attribution_id"])
                if (attribution["status"] != "confirmed" or
                        attribution["source"].get("run_id") != baseline["run_id"] or
                        any(attribution["source"].get(name) != source[name] for name in ("case_id", "check_id"))):
                    raise invalid("关联归因须已确认，且和基线 Run、Case、检查项一致。")
            if source["online_attribution_id"]:
                attribution = AttributionCenter(self.backend).detail(source["online_attribution_id"])
                measured = attribution.get("execution") or {}
                version = agent_version(baseline) or {}
                if (attribution["status"] != "confirmed" or not attribution.get("candidate_id") or
                        not attribution["source"].get("evaluation_id") or source["check_id"] is None or
                        attribution["source"]["check_id"] != source["check_id"] or
                        any(not measured.get(name) or measured[name] != version.get(key) for name, key in
                            (("agent_id", "agent_id"), ("agent_version", "config_version")))):
                    raise invalid("关联在线归因须已确认并回流，且与离线基线使用同一 Agent 配置及检查项。")
            if kind == "agent":
                version = agent_version(baseline)
                if not version or baseline.get("mode") != "external_http":
                    raise invalid("Agent 迭代基线必须是已完成的外部 Agent 执行。")
                if not any(check["status"] == "fail" for check in source_checks(baseline, source)):
                    raise invalid("Agent 迭代须关联基线中的失败 Case 与检查项。")
            baseline_calibration = None
            if kind == "evaluator":
                version = score_version(self.backend, baseline)
                baseline_calibration = calibration_result(self.backend, source["calibration_id"])
                if baseline_calibration and baseline_calibration["version_id"] != version["evaluator_version_id"]:
                    raise invalid("基线校准结果不属于基线运行绑定的独立评测器版本。")
                if baseline_calibration and baseline_calibration.get("snapshot_hash") != scoring_hash(baseline):
                    raise invalid("基线校准结果与基线报告使用的 Rubric 快照不一致。")
                if not (source["calibration_id"] or source.get("note")):
                    raise invalid("Evaluator 迭代须提供校准样本 ID 或校准来源说明。")
            planned = optional_ref(payload.get("planned_version"), "计划候选版本")
            if planned and (planned == version.get("config_version") or planned == version.get("id") or planned == version.get("evaluator_version_id")):
                raise invalid("计划候选版本必须与基线版本不同。")
            if kind == "agent" and planned:
                self.backend.agents.config(version["agent_id"], planned)
            stamp = now()
            identity = uuid4().hex
            row = {
                "iteration_id": identity, "kind": kind, "title": clean(payload["title"], "标题", 120),
                "change": clean(payload["change"], "变更方案"), "source": source,
                "baseline_run_id": baseline["run_id"], "baseline_version": version,
                "baseline_calibration": baseline_calibration,
                "planned_version": planned, "candidate_run_id": None, "status": "draft",
                "comparison": None, "review": None, "created_at": stamp, "updated_at": stamp,
                "events": [{"action": "created", "at": stamp}],
            }
            data["items"][identity] = row
            return 201, deepcopy(row)
        return self._write("create", None, payload, key, operation)

    def candidate_rescore(self, identity, payload, key):
        def operation(data):
            fields(payload, ("version_id",), ("judge_profile", "judge_model"))
            row = self._item(data, identity)
            if row["kind"] != "evaluator" or row["status"] not in ("draft", "compared"):
                raise conflict("ITERATION_NOT_OPEN", "仅未审核的评测标准方案可以试评候选标准。")
            version_id = optional_ref(payload["version_id"], "候选评测器版本")
            if not version_id or version_id == row["baseline_version"]["evaluator_version_id"]:
                raise invalid("请选择不同于基线的候选评测器版本。")
            version = EvaluatorCenter(self.backend).version(version_id)
            if version["status"] != "draft":
                raise conflict("EVALUATOR_NOT_DRAFT", "此入口用于试评未发布的候选标准。")
            request = {"evaluator_version_id": version_id, "judge_profile": "off",
                       **{name: payload[name] for name in ("judge_profile", "judge_model") if name in payload}}
            scoped_key = "iteration-rescore:" + fingerprint([identity, key])
            status, result = self.backend.rescore(row["baseline_run_id"], request, scoped_key,
                                                  allow_draft_evaluator=True)
            row["updated_at"] = now()
            row["events"].append({"action": "candidate_rescore", "at": row["updated_at"],
                                  "candidate_run_id": result["run_id"], "version_id": version_id})
            return status, result
        return self._write("candidate_rescore", identity, payload, key, operation)

    def compare(self, identity, payload, key):
        def operation(data):
            fields(payload, ("candidate_run_id",), ("candidate_calibration_id",))
            row = self._item(data, identity)
            if row["status"] not in ("draft", "compared"):
                raise conflict("ITERATION_CLOSED", "已审核方案不可重新绑定，需另建方案。")
            candidate = self.backend.report(payload["candidate_run_id"])
            calibration_id = optional_ref(payload.get("candidate_calibration_id"), "候选校准结果")
            if row["kind"] == "agent" and calibration_id:
                raise invalid("Agent 迭代不使用评测器候选校准结果。")
            comparison = assess(self.backend, row, candidate, calibration_id)
            row.update(candidate_run_id=candidate["run_id"], comparison=comparison,
                       status="compared", updated_at=now())
            row["events"].append({"action": "compared", "at": row["updated_at"],
                                  "candidate_run_id": candidate["run_id"], "comparison": comparison})
            return 200, deepcopy(row)
        return self._write("compare", identity, payload, key, operation)

    def review(self, identity, payload, key):
        def operation(data):
            fields(payload, ("decision", "reviewer", "reason"))
            row = self._item(data, identity)
            if row["status"] != "compared":
                raise conflict("ITERATION_NOT_REVIEWABLE", "只有已比较且未审核的方案可以审核。")
            decision = payload["decision"]
            if decision not in ("approve", "reject"):
                raise invalid("decision 须为 approve 或 reject。")
            required = "pass" if row["kind"] == "agent" else "reviewable"
            if decision == "approve" and row["comparison"]["gate"] != required:
                raise conflict("ITERATION_GATE_NOT_MET", "回归未满足本闭环的人工确认前提。", {
                    "reasons": row["comparison"]["reasons"]})
            if decision == "approve" and row["kind"] == "evaluator":
                calibration = row["comparison"].get("candidate_calibration")
                if calibration:
                    current = EvaluatorCenter(self.backend).version(calibration["version_id"])
                    if fingerprint(current["rubrics"]) != calibration["snapshot_hash"]:
                        raise conflict("EVALUATOR_DRAFT_CHANGED", "候选 Rubric 已修改，请重新试评和校准后再审核。")
            stamp = now()
            review = {"decision": decision, "reviewer": clean(payload["reviewer"], "审核人", 120),
                      "reason": clean(payload["reason"], "审核意见"), "at": stamp,
                      "candidate_run_id": row["candidate_run_id"], "automatic_publish": False}
            row.update(review=review, status="approved" if decision == "approve" else "rejected", updated_at=stamp)
            row["events"].append({"action": row["status"], **review})
            return 200, deepcopy(row)
        return self._write("review", identity, payload, key, operation)

    def release(self, identity, payload, key):
        def operation(data):
            fields(payload, ())
            row = self._item(data, identity)
            comparison = row["comparison"] or {}
            if (row["kind"] != "evaluator" or row["status"] != "approved" or
                    not comparison.get("candidate_calibration")):
                raise conflict("ITERATION_NOT_APPROVED", "请先校准并审核通过候选评测器版本。")
            if row.get("release"):
                return 200, deepcopy(row)
            version_id = comparison["candidate_version"]["evaluator_version_id"]
            center = EvaluatorCenter(self.backend)
            current = center.version(version_id)
            if fingerprint(current["rubrics"]) != comparison["candidate_calibration"]["snapshot_hash"]:
                raise conflict("EVALUATOR_DRAFT_CHANGED", "候选 Rubric 已修改，请重新试评和校准后再审核发布。")
            published = center.publish(version_id)
            stamp = now()
            row.update(release={"version_id": version_id, "published_at": published["published_at"], "at": stamp},
                       updated_at=stamp)
            row["events"].append({"action": "released", **row["release"]})
            return 200, deepcopy(row)
        return self._write("release", identity, payload, key, operation)
