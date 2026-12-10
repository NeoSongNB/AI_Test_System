"""Independent evaluator versions, review records, calibration and re-score orchestration.

This small local repository has an atomic JSON boundary; it does not mutate
historic execution records or published standards.  Actual scoring delegates
to the existing engine.
"""
from collections import Counter, defaultdict
from itertools import combinations
from uuid import uuid4

from .assertions import json_value, normalize_assertion, path_parts
from .checks import DIMENSIONS, STATUSES, combine, evaluate
from .data import identifier, normalize_suite
from .catalog import suite_definition
from .case_center import standards
from .explainability import inherit_metadata
from .store import (conflict, fields, fingerprint, invalid, missing, now,
                    read_json, run_dir, write_json)

CATEGORIES = ("must_pass", "diagnostic", "high_risk")


def clean_text(value, name, limit=512):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        raise invalid(f"{name} 须为 1–{limit} 字符的文本。")
    return value.strip()


def description_text(value):
    if not isinstance(value, str) or len(value) > 4000:
        raise invalid("description 须为不超过 4000 字符的文本。")
    return value.strip()


def result_status(value):
    if value not in STATUSES:
        raise invalid("判定必须为 pass、fail、unknown 或 na。")
    return value


def rubrics(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
        raise invalid("rubrics 须为 1 至 50 项。")
    result = []
    occupied = set()
    for row in rows:
        fields(row, ("category", "check"), ("case_ids",))
        category, check = row["category"], row["check"]
        if category not in CATEGORIES or not isinstance(check, dict):
            raise invalid("Rubric 须包含有效分类及声明式检查。")
        if "required" in check and check["required"] is not (category != "diagnostic"):
            raise invalid("required 必须与分类一致。")
        check = {**check, "required": category != "diagnostic"}
        # Expected references can be reusable across cases; validate their
        # paths now and let the actual run snapshot validate the value.
        preview = dict(check)
        if "expected_ref" in preview:
            if "expected" in preview:
                raise invalid("只能指定 expected 或 expected_ref。")
            path_parts(preview.pop("expected_ref"))
            kind = check.get("type")
            if not isinstance(kind, str):
                raise invalid("检查 type 无效。")
            preview["expected"] = {"exists": True, "lte": 0, "gte": 0,
                                   "length_equals": 0}.get(kind, "")
        normalize_assertion(preview, {}, DIMENSIONS, identifier)
        check_id = check["check_id"]
        if check_id in occupied:
            raise invalid("同一评测器版本的 Rubric ID 必须唯一。")
        occupied.add(check_id)
        case_ids = row.get("case_ids", [])
        if not isinstance(case_ids, list) or len(case_ids) > 50 or any(not identifier(x) for x in case_ids):
            raise invalid("case_ids 须为有效用例 ID 列表，空列表表示适用所有用例。")
        result.append({"category": category, "check": check, "case_ids": list(dict.fromkeys(case_ids))})
    json_value(result, 192 * 1024, "rubrics")
    return result


def gate_status(checks):
    """Only applicable must-pass and high-risk checks affect the release gate."""
    gated = [item["status"] for item in checks if item["category"] != "diagnostic"]
    return combine(gated)


def agreement(pairs):
    matrix = {a: {b: 0 for b in STATUSES} for a in STATUSES}
    for reference, verdict in pairs:
        matrix[reference][verdict] += 1
    total = sum(sum(row.values()) for row in matrix.values())
    binary = sum(matrix[a][b] for a in ("pass", "fail") for b in ("pass", "fail"))
    return {"total": total, "agreement": sum(matrix[x][x] for x in STATUSES) / total if total else None,
            "decidable_pairs": binary,
            "binary_agreement": (matrix["pass"]["pass"] + matrix["fail"]["fail"]) / binary if binary else None,
            "false_positive": matrix["fail"]["pass"], "false_negative": matrix["pass"]["fail"],
            "unknown_count": sum(row["unknown"] for row in matrix.values()),
            "confusion_matrix": matrix}


class EvaluatorCenter:
    def __init__(self, backend, online=None):
        self.backend = backend
        self.online = online
        self.path = backend.runs.parent / "evaluator-center.json"

    def load(self):
        data = read_json(self.path) if self.path.is_file() else {}
        for name in ("versions", "reviews", "samples", "rescores", "calibrations"):
            data.setdefault(name, {})
        return data

    def save(self, data):
        write_json(self.path, data)

    def list_versions(self):
        return sorted(self.load()["versions"].values(), key=lambda row: row["created_at"], reverse=True)

    def version(self, version_id, data=None, published=False):
        if not isinstance(version_id, str):
            raise invalid("version_id 须为字符串。")
        data = self.load() if data is None else data
        version = data["versions"].get(version_id)
        if version is None:
            raise missing("评测器版本")
        if published and version["status"] != "published":
            raise conflict("EVALUATOR_NOT_PUBLISHED", "请先发布评测器版本。")
        return version

    def edit(self, version_id, payload):
        fields(payload, (), ("title", "description", "rubrics"))
        data = self.load()
        version = self.version(version_id, data)
        if version["status"] != "draft":
            raise conflict("EVALUATOR_VERSION_FROZEN", "已发布的评测器版本不可编辑，请派生草稿。")
        if "title" in payload:
            version["title"] = clean_text(payload["title"], "title")
        if "description" in payload:
            version["description"] = description_text(payload["description"])
        if "rubrics" in payload:
            version["rubrics"] = rubrics(payload["rubrics"])
        self.save(data)
        return version

    def create(self, payload):
        fields(payload, ("evaluator_id", "title", "rubrics"), ("description", "parent_version_id"))
        identity = payload["evaluator_id"]
        if not identifier(identity):
            raise invalid("evaluator_id 须为有效标识符。")
        title = clean_text(payload["title"], "title")
        description = description_text(payload.get("description", ""))
        data = self.load()
        parent = payload.get("parent_version_id")
        if parent is not None:
            if not isinstance(parent, str) or self.version(parent, data)["evaluator_id"] != identity:
                raise invalid("父版本须属于同一评测器。")
        rows = [v for v in data["versions"].values() if v["evaluator_id"] == identity]
        version_id = uuid4().hex
        version = {"version_id": version_id, "evaluator_id": identity,
                   "version": str(max((int(x["version"]) for x in rows), default=0) + 1),
                   "title": title, "description": description, "parent_version_id": parent,
                   "rubrics": rubrics(payload["rubrics"]), "status": "draft", "created_at": now(),
                   "published_at": None}
        data["versions"][version_id] = version
        self.save(data)
        return version

    def publish(self, version_id):
        data = self.load()
        version = self.version(version_id, data)
        if version["status"] != "published":
            version.update(status="published", published_at=now(),
                           snapshot_hash=fingerprint(version["rubrics"]))
            self.save(data)
        return version

    def completed(self, run_id):
        status = self.backend.run_status(run_id)
        if status["status"] != "completed":
            raise conflict("RUN_NOT_COMPLETED", "仅可使用已完成的评测运行。")
        return status

    def case_snapshot(self, run_id, case_id):
        self.completed(run_id)
        path = run_dir(self.backend.runs, run_id) / "suite.json"
        if not path.is_file():
            raise conflict("SNAPSHOT_MISSING", "历史运行未保存用例快照。")
        case = next((row for row in read_json(path)["cases"] if row["case_id"] == case_id and row["enabled"]), None)
        if case is None:
            raise missing("用例快照")
        return case

    def target(self, payload):
        run_id, case_id, check_id = (payload[k] for k in ("run_id", "case_id", "check_id"))
        index = payload.get("repeat_index", 0)
        if not isinstance(run_id, str) or not identifier(case_id) or not identifier(check_id):
            raise invalid("运行、用例及检查 ID 无效。")
        if type(index) is not int or index < 0:
            raise invalid("repeat_index 须为非负整数。")
        self.completed(run_id)
        record = self.backend.case_result(run_id, case_id, index)
        check = next((item for item in record.get("checks", []) if item["check_id"] == check_id), None)
        if check is None:
            raise missing("检查结果")
        return {"run_id": run_id, "case_id": case_id, "repeat_index": index, "check_id": check_id,
                "trace_snapshot_id": record.get("trace_snapshot_id"),
                "automatic": {"status": check["status"], "reason": check.get("reason"),
                              "evidence_refs": check.get("evidence_refs", [])}}

    def online_target(self, review_id, check_id):
        if not self.online:
            raise missing("在线复核")
        if not isinstance(review_id, str) or not identifier(check_id):
            raise invalid("复核及检查 ID 无效。")
        row = self.online.review_detail(review_id)
        if row["status"] != "completed":
            raise conflict("ONLINE_NOT_FINISHED", "只有已完成的在线评测可以提交人工判定。")
        check = next((check for check in row["rubric_results"] if check["check_id"] == check_id), None)
        if check is None:
            raise missing("检查结果")
        return {**{name: row[name] for name in ("evaluation_id", "online_execution_id", "case_id", "trace_refs",
                                               "evaluator_version", "evidence_snapshot_id")},
                "online_review_id": review_id, "check_id": check_id,
                "automatic": {"status": check["status"], "reason": check.get("reason"),
                              "evidence_refs": check.get("evidence_refs", []),
                              "trace_refs": check.get("trace_refs", [])}}

    def review(self, payload):
        common = ("check_id", "reviewer", "status", "reason")
        if isinstance(payload, dict) and "online_review_id" in payload:
            fields(payload, ("online_review_id", *common))
            target = self.online_target(payload["online_review_id"], payload["check_id"])
        else:
            fields(payload, ("run_id", "case_id", *common), ("repeat_index",))
            target = self.target(payload)
        reviewer = clean_text(payload["reviewer"], "reviewer", 120)
        status = result_status(payload["status"])
        reason = clean_text(payload["reason"], "reason", 4000)
        data = self.load()
        for row in data["reviews"].values():
            if row["target"] == target and row["reviewer"] == reviewer:
                if row["human"]["status"] == status and row["human"]["reason"] == reason:
                    return row
                raise conflict("REVIEW_EXISTS", "此评测员已提交独立判定；请使用不同评测员进行复核。")
        review_id = uuid4().hex
        row = {"review_id": review_id, "target": target, "reviewer": reviewer,
               "human": {"status": status, "reason": reason}, "created_at": now()}
        data["reviews"][review_id] = row
        self.save(data)
        return row

    def reviews(self, run_id=None):
        return sorted((r for r in self.load()["reviews"].values()
                       if run_id is None or r["target"].get("run_id") == run_id),
                      key=lambda row: row["created_at"], reverse=True)

    def reviewed_online_checks(self):
        with self.backend.lock:
            rows = self.load()["reviews"].values()
        reviewed = defaultdict(set)
        for row in rows:
            target = row["target"]
            if "online_review_id" in target:
                reviewed[target["online_review_id"]].add(target["check_id"])
        return reviewed

    def calibration_sample(self, payload):
        fields(payload, ("review_id", "kind", "confirmed_by"), ("note",))
        if payload["kind"] not in ("good", "bad", "boundary"):
            raise invalid("校准样本类型须为 good、bad 或 boundary。")
        data = self.load()
        review_id = payload["review_id"]
        if not isinstance(review_id, str) or review_id not in data["reviews"]:
            raise missing("人工评测记录")
        review = data["reviews"][review_id]
        if any(row["target"] == review["target"] for row in data["samples"].values()):
            raise conflict("SAMPLE_EXISTS", "此检查证据已经入校准集。")
        note = payload.get("note", "")
        if not isinstance(note, str) or len(note) > 4000:
            raise invalid("note 须为不超过 4000 字符的文本。")
        sample_id = uuid4().hex
        sample = {"sample_id": sample_id, "kind": payload["kind"], "review_id": review_id,
                  "target": review["target"], "expected_status": review["human"]["status"],
                  "confirmed_by": clean_text(payload["confirmed_by"], "confirmed_by", 120),
                  "note": note.strip(), "created_at": now()}
        data["samples"][sample_id] = sample
        self.save(data)
        return sample

    def samples(self):
        return sorted(self.load()["samples"].values(), key=lambda row: row["created_at"], reverse=True)

    @staticmethod
    def matching(version, case_id):
        return [item for item in version["rubrics"] if not item["case_ids"] or case_id in item["case_ids"]]

    def calibrate(self, payload):
        fields(payload, ("version_id",), ("sample_ids",))
        data = self.load()
        if not isinstance(payload["version_id"], str):
            raise invalid("version_id 须为字符串。")
        version = self.version(payload["version_id"], data)
        selected = payload.get("sample_ids", list(data["samples"]))
        if not isinstance(selected, list) or any(not isinstance(x, str) or x not in data["samples"] for x in selected):
            raise invalid("sample_ids 包含未知样本。")
        if len(selected) > 1000:
            raise invalid("单批最多校准 1000 个样本。")
        records, online_records = {}, {}
        rows = []
        for sample_id in dict.fromkeys(selected):
            sample = data["samples"][sample_id]
            target = sample["target"]
            case_id, check_id = target["case_id"], target["check_id"]
            definition = next((r["check"] for r in self.matching(version, case_id)
                               if r["check"]["check_id"] == check_id), None)
            if definition is None:
                verdict, reason = "unknown", "此评测器版本没有对应检查项。"
            else:
                if online_id := target.get("online_review_id"):
                    if online_id not in online_records:
                        online_records[online_id] = self.online.review_detail(online_id)["evidence"] if self.online else {}
                    frozen = online_records[online_id]
                    case, record = {"expected": frozen.get("reference") or {}}, frozen.get("record")
                else:
                    run_id, index = target["run_id"], target["repeat_index"]
                    case = self.case_snapshot(run_id, case_id)
                    if run_id not in records:
                        records[run_id] = self.backend.records(run_id)["records"]
                    record = next((r for r in records[run_id]
                                   if r["case_id"] == case_id and r["repeat_index"] == index), None)
                if record is None:
                    verdict, reason = "unknown", "缺少原始执行记录。"
                else:
                    try:
                        normalize_assertion(definition, case["expected"], DIMENSIONS, identifier)
                        result = evaluate({**case, "checks": [definition]}, record, {})["checks"][0]
                        verdict, reason = result["status"], result["reason"]
                    except Exception:  # invalid historical references do not create a fabricated verdict
                        verdict, reason = "unknown", "历史证据与此 Rubric 不兼容。"
            rows.append({"sample_id": sample_id, "check_id": check_id,
                         "reference": sample["expected_status"], "verdict": verdict, "reason": reason})
        human_pairs = []
        for sample_id in dict.fromkeys(selected):
            target = data["samples"][sample_id]["target"]
            verdicts = [review["human"]["status"] for review in data["reviews"].values()
                        if review["target"] == target]
            human_pairs.extend(combinations(verdicts, 2))
        calibration_id = uuid4().hex
        result = {"calibration_id": calibration_id, "version_id": version["version_id"], "samples": rows,
                  "created_at": now(), "snapshot_hash": fingerprint(version["rubrics"]),
                  "human_machine": agreement((row["reference"], row["verdict"]) for row in rows),
                  "human_human": agreement(human_pairs),
                  "notes": "确定性检查复用原始执行记录；未调用 LLM 裁判，语义检查可能为 unknown。"}
        data["calibrations"][calibration_id] = result
        self.save(data)
        return result

    def calibration_result(self, calibration_id):
        result = self.load()["calibrations"].get(calibration_id)
        if result is None:
            raise missing("校准结果")
        return result

    def rescore(self, payload, key):
        fields(payload, ("version_id", "source_run_id"), ("judge_profile", "judge_model"))
        data = self.load()
        if not all(isinstance(payload[k], str) for k in ("version_id", "source_run_id")):
            raise invalid("version_id 和 source_run_id 须为字符串。")
        version = self.version(payload["version_id"], data, published=True)
        run_id = payload["source_run_id"]
        self.completed(run_id)
        path = run_dir(self.backend.runs, run_id) / "suite.json"
        if not path.is_file():
            raise conflict("SNAPSHOT_MISSING", "历史运行未保存用例快照。")
        _, snapshot = apply_to_suite(self.backend, read_json(path), version["version_id"])
        categories = snapshot["categories"]
        request = {"evaluator_version_id": version["version_id"],
                   **{name: payload[name] for name in ("judge_profile", "judge_model") if name in payload}}
        # Backend maintains persistent idempotency receipts.  Namespace the key
        # so retrying an Evaluator request cannot replay an unrelated run.
        scoped_key = "evaluator:" + fingerprint({"version_id": version["version_id"], "key": key})
        _, response = self.backend.rescore(run_id, request, scoped_key)
        result_id = response["run_id"]
        data["rescores"].setdefault(result_id, {"run_id": result_id, "source_run_id": run_id,
                                       "version_id": version["version_id"],
                                       "scoring_snapshot_hash": version["snapshot_hash"], "categories": categories,
                                       "created_at": now()})
        self.save(data)
        return {**response, "evaluator_version_id": version["version_id"]}

    def rescore_runs(self):
        data = self.load()
        return [{**row, "status": self.backend.run_status(row["run_id"])["status"]}
                for row in reversed(list(data["rescores"].values()))]

    def summary(self, run_id):
        data = self.load()
        binding = data["rescores"].get(run_id)
        self.completed(run_id)
        report = self.backend.report(run_id)
        if binding is None:
            version_id = report.get("evaluator_version_id")
            snapshot = report.get("evaluator_snapshot") or {}
            if not version_id:
                raise missing("评测器运行绑定")
            categories = snapshot.get("categories") or {
                row["case_id"]: {check["check_id"]: check["category"] for check in row["checks"]
                                 if check.get("category") in CATEGORIES} for row in report["cases"]}
            binding = {"run_id": run_id, "source_run_id": report.get("source_run_id"),
                       "version_id": version_id, "scoring_snapshot_hash": report.get("evaluator_snapshot_hash"),
                       "categories": categories, "created_at": report.get("created_at")}
        rows = []
        for trial in report["cases"]:
            categories = binding["categories"].get(trial["case_id"], {})
            by_id = {check["check_id"]: check for check in trial["checks"]}
            checks = [{"check_id": identity, "category": category,
                       "status": by_id.get(identity, {}).get("status", "unknown"),
                       "reason": by_id.get(identity, {}).get("reason", "缺少评测结果。"),
                       "evidence_refs": by_id.get(identity, {}).get("evidence_refs", [])}
                      for identity, category in categories.items()]
            rows.append({"case_id": trial["case_id"], "repeat_index": trial["repeat_index"],
                         "gate_status": gate_status(checks), "checks": checks})
        return {**binding, "rows": rows,
                "gate_status": combine(row["gate_status"] for row in rows),
                "by_category": {cat: dict(Counter(c["status"] for row in rows for c in row["checks"]
                                                   if c["category"] == cat)) for cat in CATEGORIES}}


def apply_to_suite(backend, suite, version_id, *, allow_draft=False):
    """Return a separate scored suite and immutable evaluator metadata.

    The catalog and original Case version are not edited.  The caller can
    persist the returned snapshot alongside Run/Trial or policy snapshots.
    """
    if not isinstance(version_id, str):
        raise invalid("evaluator_version_id 须为字符串。")
    version = EvaluatorCenter(backend).version(version_id, published=not allow_draft)
    definition = suite_definition(suite)
    original = {case["case_id"]: case for case in definition["cases"]}
    categories = {}
    for case in definition["cases"]:
        if not case["enabled"]:
            continue
        selected = EvaluatorCenter.matching(version, case["case_id"])
        if not selected:
            raise invalid(f"用例 {case['case_id']} 没有适用的 Rubric；请完善评测器版本。")
        categories[case["case_id"]] = {row["check"]["check_id"]: row["category"] for row in selected}
        # Remove only stale scoring annotations; preserve unrelated task data.
        original[case["case_id"]] = dict(case)
        case.pop("explainability", None)
        case.update(checks=[row["check"] for row in selected], guard_for=[])
    normalized = normalize_suite(definition)
    for case in normalized["cases"]:
        if case["enabled"]:
            inherit_metadata(original[case["case_id"]], case)
    enriched = {**suite, **normalized}
    snapshot = {"version_id": version["version_id"], "evaluator_id": version["evaluator_id"],
                "version": version["version"], "snapshot_hash": version.get("snapshot_hash") or fingerprint(version["rubrics"]),
                "categories": categories, "rubrics": version["rubrics"]}
    enriched["evaluator_snapshot"] = snapshot
    enriched["scoring_snapshot"] = {**(suite.get("scoring_snapshot") or {}),
                                    "cases": [standards(case) for case in enriched["cases"]],
                                    "evaluator": snapshot}
    return enriched, snapshot
