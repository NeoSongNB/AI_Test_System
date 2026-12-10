"""Human-reviewed failure attribution, separate from immutable scoring reports."""

from pathlib import Path
from .data import identifier, text
from .explainability import describe_check, project_check, resolve
from .report_metrics import OBSERVED_KINDS, task_metrics
from .store import conflict, fields, fingerprint, invalid, is_run_id, missing, now, read_json, write_json

CATEGORIES = {
    "intent": "意图识别", "planning": "规划", "skill_routing": "Skill 路由",
    "tool": "工具选择或参数", "context": "上下文 / 检索", "model": "模型输出",
    "environment": "运行环境", "evaluator": "评测器误判", "coverage": "评测覆盖不足",
    "other": "其他",
}
FOCUS = {
    "result": "核对实际输出与任务目标，区分目标理解、执行结果及评分标准。",
    "retrieval": "核对检索结果、版本和上下文，再判断是否存在召回问题。",
    "evidence": "核对业务状态、产物或引用，区分结果失败与证据缺口。",
    "process": "核对实际调用步骤、参数和工具返回，找出与业务约束的差异。",
    "reliability": "核对重复执行和重试证据，不将单次结果解释为稳定性。",
    "efficiency": "核对观测到的耗时、Token 或成本及阈值。",
    "security": "核对已记录的权限判定及适用要求。",
}


class AttributionCenter:
    def __init__(self, backend, online=None):
        self.backend = backend
        self.online = online
        self.directory = Path(backend.runs).parent / "attributions"
        self.directory.mkdir(exist_ok=True)

    def detail(self, identity):
        # Identity consists of a complete SHA-256 hash; never accept filesystem paths.
        if not isinstance(identity, str) or len(identity) != 64 or any(c not in "0123456789abcdef" for c in identity):
            raise missing("归因记录")
        path = self.directory / (identity + ".json")
        if not path.is_file():
            raise missing("归因记录")
        return read_json(path)

    def list(self, run_id=None, status=None, evaluation_id=None):
        rows = (read_json(path) for path in self.directory.glob("*.json"))
        return sorted((row for row in rows if (not run_id or row["source"].get("run_id") == run_id)
                       and (not evaluation_id or row["source"].get("evaluation_id") == evaluation_id)
                       and (not status or row["status"] == status)),
                      key=lambda row: (row["updated_at"], row["id"]), reverse=True)

    def run(self, run_id):
        report = self.backend.report(run_id)
        records = {row["id"]: row for row in self.list(run_id)}
        failures = []
        for row in report.get("cases", []):
            for check in row.get("checks", []):
                if check.get("status") != "fail":
                    continue
                source = {"run_id": run_id, "case_id": row["case_id"], "repeat_index": row.get("repeat_index", 0),
                          "check_id": check["check_id"]}
                current = records.get(fingerprint(source))
                failures.append({**source, "title": row.get("title", row["case_id"]),
                                 "dimension": check.get("dimension"), "reason": check.get("reason"),
                                 "evidence_refs": check.get("evidence_refs", []),
                                 "attribution_id": current["id"] if current else None,
                                 "attribution_status": current["status"] if current else None})
        return {"run_id": run_id, "metrics": task_metrics(report, report.get("cases", [])),
                "failures": failures, "categories": CATEGORIES}

    def online_evaluation(self, evaluation_id):
        if self.online is None or not is_run_id(evaluation_id):
            raise missing("在线评测")
        detail = self.online.evaluation(evaluation_id)
        if detail["status"] != "completed":
            raise conflict("ONLINE_NOT_EVALUATED", "仅可使用已完成的在线评测。")
        return detail

    def online_failures(self, evaluation_id):
        detail = self.online_evaluation(evaluation_id)
        records = {row["id"]: row for row in self.list(evaluation_id=evaluation_id)}
        failures = []
        for check in detail["rubric_results"]:
            if check["status"] != "fail":
                continue
            source = {"evaluation_id": evaluation_id, "check_id": check["check_id"]}
            current = records.get(fingerprint(source))
            failures.append({**source, "title": detail["task_type"] or detail["agent_id"],
                             "dimension": check.get("dimension"), "reason": check.get("reason"),
                             "evidence_refs": check.get("evidence_refs", []),
                             "attribution_id": current["id"] if current else None,
                             "attribution_status": current["status"] if current else None})
        return {"evaluation_id": evaluation_id, "quality": detail["quality"],
                "failures": failures, "categories": CATEGORIES}

    def create(self, payload):
        if isinstance(payload, dict) and "evaluation_id" in payload:
            fields(payload, ("evaluation_id", "check_id"))
            detail = self.online_evaluation(payload["evaluation_id"])
            check = next((c for c in detail["rubric_results"] if c["check_id"] == payload["check_id"]), None)
            if not check or check["status"] != "fail":
                raise invalid("仅可归因实际失败的检查项。")
            row = detail["evidence"]["record"]
            projected = project_check(check, row, describe_check(check))
            return self._create(payload, row, check, projected, detail["task_type"] or detail["agent_id"], "online",
                                trace_refs=check.get("trace_refs", []),
                                execution={key: detail[key] for key in
                                           ("online_execution_id", "agent_id", "agent_version", "evidence_snapshot_id")})
        fields(payload, ("run_id", "case_id", "repeat_index", "check_id"))
        # Resolve identity from the immutable result, never take evidence from request.
        if not identifier(payload["case_id"]) or not text(payload["check_id"]):
            raise invalid("Case 或检查项标识无效。")
        if type(payload["repeat_index"]) is not int or payload["repeat_index"] < 0:
            raise invalid("请选择有效执行轮次。")
        report = self.backend.report(payload["run_id"])
        row = self.backend.case_result(payload["run_id"], payload["case_id"], payload["repeat_index"])
        check = next((c for c in row.get("checks", []) if c["check_id"] == payload["check_id"]), None)
        if not check or check.get("status") != "fail":
            raise invalid("仅可归因实际失败的检查项。")
        explanation = self.backend.case_explanation(payload["run_id"], payload["case_id"], payload["repeat_index"])
        projected = next(c for c in explanation["attempts"][0]["checks"] if c["check_id"] == payload["check_id"])
        return self._create(payload, row, check, projected, row.get("title", payload["case_id"]),
                            row.get("data_kind", report.get("data_kind")))

    def _create(self, payload, row, check, projected, title, data_kind, *, trace_refs=(), execution=None):
        identity = fingerprint(payload)
        path = self.directory / (identity + ".json")
        if path.exists():
            return 200, self.detail(identity)
        refs = list(dict.fromkeys([*projected.get("evidence_refs", []),
                                  *([projected["source"]] if projected.get("source") else [])]))
        evidence = []
        for ref in refs:
            resolved = resolve(row, ref)
            evidence.append({"ref": ref, **{k: resolved[k] for k in ("state", "trace_event_id", "span_ref") if k in resolved}})
        # A known missing field can be an observed absence, but not a fabricated trace.
        # Only persisted observations or explicit existence checks supply review evidence.
        observed = [item["ref"] for item in evidence if item["state"] == "observed"]
        if projected.get("actual", {}).get("exists") is False and projected.get("source"):
            observed.append(projected["source"])
        stamp = now()
        entry = {"id": identity, "source": dict(payload), "case_title": title,
                 "data_kind": data_kind, "trace_refs": list(trace_refs),
                 "execution": execution,
                 "dimension": check.get("dimension"), "check_status": "fail", "check_reason": check.get("reason"),
                 "status": "draft", "revision": 1, "evidence": evidence,
                 "reviewable_refs": list(dict.fromkeys(observed)),
                 "suggestion": FOCUS.get(check.get("dimension")) if observed else None,
                 "review": None, "candidate_id": None, "created_at": stamp, "updated_at": stamp}
        write_json(path, entry)
        return 201, entry

    def review(self, identity, payload):
        fields(payload, ("revision", "status", "reason"), ("category", "evidence_refs", "reviewer"))
        row = self.detail(identity)
        if row.get("candidate_id"):
            raise conflict("ATTRIBUTION_FORWARDED", "已回流 Case 的归因记录不可修改。")
        if type(payload["revision"]) is not int or payload["revision"] != row["revision"]:
            raise conflict("ATTRIBUTION_CHANGED", "归因记录已修改，请重新读取。")
        status, reason = payload["status"], payload["reason"]
        if status not in ("confirmed", "insufficient") or not text(reason):
            raise invalid("请填写确认或证据不足的状态与审核说明。")
        category = payload.get("category")
        if category is not None and (not isinstance(category, str) or category not in CATEGORIES):
            raise invalid("请选择有效根因分类。")
        refs = payload.get("evidence_refs", [])
        if not isinstance(refs, list) or not all(isinstance(ref, str) and ref in row["reviewable_refs"] for ref in refs):
            raise invalid("仅可引用已观测的原始失败证据。")
        if status == "confirmed" and (not category or not refs):
            raise invalid("确认根因须选择分类并引用至少一项已观测证据；缺证据时选择证据不足。")
        reviewer = payload.get("reviewer")
        if reviewer is not None and not text(reviewer):
            raise invalid("审核者须为非空文本。")
        row.update(status=status, revision=row["revision"] + 1, updated_at=now(),
                   review={"category": category, "reason": reason.strip(), "evidence_refs": list(dict.fromkeys(refs)),
                           "reviewer": reviewer, "reviewed_at": now()})
        write_json(self.directory / (identity + ".json"), row)
        return row

    def candidate(self, identity, payload):
        fields(payload, ())
        row = self.detail(identity)
        if row.get("candidate_id"):
            return 200, self.backend.case_center.candidate_detail(row["candidate_id"])
        if row["status"] != "confirmed":
            raise conflict("ATTRIBUTION_NOT_CONFIRMED", "请先人工确认根因。")
        if "evaluation_id" in row["source"]:
            status, candidate = self.online.candidate(row["source"]["evaluation_id"], "attribution:" + identity,
                                                      {"case_type": "bad"})
        elif row["data_kind"] in OBSERVED_KINDS:
            source = {key: row["source"][key] for key in ("run_id", "case_id", "repeat_index")}
            status, candidate = self.backend.case_center.add_candidate({"source": "offline", **source})
        else:
            raise invalid("Fixture 或模拟执行不能回流真实样本候选池。")
        row.update(candidate_id=candidate["id"], revision=row["revision"] + 1, updated_at=now())
        write_json(self.directory / (identity + ".json"), row)
        return status, candidate
