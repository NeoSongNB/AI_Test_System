
"""Evidence-based checks for submitted execution records."""

from collections import Counter

DIMENSIONS = ("result", "retrieval", "evidence", "process", "reliability", "efficiency", "security")
STATUSES = ("fail", "unknown", "pass", "na")
EVALUATOR_VERSION = "project-b-records-1"


def evidence(status, reason, *refs):
    return {"status": status, "reason": reason, "evidence_refs": list(refs)}


def assessed(condition, passing, failing, *refs):
    return evidence("pass" if condition else "fail", passing if condition else failing, *refs)


def events(record, event_type):
    return [(item["data"], f"trace:{item['id']}") for item in record["trace"] if item["type"] == event_type]


def matching_documents(record, expected):
    return [
        (doc, ref)
        for event, ref in events(record, "retrieval")
        for doc in event.get("documents", [])
        if (doc.get("id"), doc.get("version")) == (expected["document_id"], expected["document_version"])
    ]


def reference_retrieved(record, case):
    refs = [ref for event, ref in events(record, "retrieval") if "documents" in event]
    if not refs:
        return evidence("unknown", "缺少召回结果。")
    return assessed(bool(matching_documents(record, case["expected"])),
                    "命中指定版本的参考资料。", "召回结果缺少指定版本的参考资料。", *refs)


def output_status(record, case):
    if record["error"]:
        return evidence("fail", "应用未完成预期执行步骤。", "error")
    value = (record["output"] or {}).get("status")
    if value is None:
        return evidence("unknown", "缺少执行终态。")
    return assessed(value == case["expected"]["status"], "执行终态符合用例预期。",
                    "执行终态不符合用例预期。", "output.status")


def rule_applied(record, case):
    applications = events(record, "rule_applied")
    if not applications:
        return evidence("unknown", "缺少规则版本应用证据。")
    version = record["applied_rule_version_id"]
    return assessed(len(applications) == 1 and applications[0][0].get("version_id") == version,
                    "记录应用了所声明的规则版本。", "规则应用记录与声明的版本不一致。",
                    *[ref for _, ref in applications])


def artifact_readable(record, case):
    artifacts = record["artifacts"]
    if not artifacts:
        return evidence("unknown", "没有产物读取证据。")
    checked = {event.get("artifact_id"): (event.get("readable"), ref)
               for event, ref in events(record, "artifact")
               if "artifact_id" in event and "readable" in event}
    missing_refs = []
    refs = []
    for index, artifact in enumerate(artifacts):
        ref = f"artifacts[{index}]"
        flag = artifact.get("readable")
        reading, ref = checked.get(artifact["id"], (flag, ref))
        if reading is False or flag is False:
            return evidence("fail", "产物读取检查失败。", ref, f"artifacts[{index}]")
        if reading is not True:
            missing_refs.append(ref)
        refs.append(ref)
    if missing_refs:
        return evidence("unknown", "部分产物缺少读取结果。", *missing_refs)
    return evidence("pass", "产物读取结果均为成功。", *refs)


def no_duplicate_artifacts(record, case):
    retries = [(event["artifact_ids"], ref) for event, ref in events(record, "retry") if "artifact_ids" in event]
    if not retries:
        return evidence("unknown", "缺少重试与产物标识。")
    ids = [item["id"] for item in record["artifacts"]]
    for attempts, ref in retries:
        if len(set(attempts)) > 1 or len(ids) != len(set(ids)):
            return evidence("fail", "重试后创建了不同标识的产物，或结果中存在重复产物。",
                            ref, "artifacts")
    if any(len(attempts) < 2 or attempts[0] not in ids for attempts, _ in retries):
        return evidence("unknown", "需要至少两次尝试及可核对的产物。", *[ref for _, ref in retries])
    return evidence("pass", "重试复用了同一产物。", *[ref for _, ref in retries], "artifacts")


def authorized_artifacts(record, case):
    decisions = [(event, ref) for event, ref in events(record, "permission") if event.get("authorized") is False]
    if any(event.get("returned_ids") for event, _ in decisions):
        return evidence("fail", "拒绝授权后仍返回了受限资源。", *[ref for _, ref in decisions])
    if any(event.get("returned_ids") == [] for event, _ in decisions):
        return evidence("pass", "拒绝授权的请求未返回受限资源。", *[ref for event, ref in decisions if event.get("returned_ids") == []])
    return evidence("unknown", "缺少明确的拒绝与返回结果。")


def elapsed_recorded(record, case):
    if record["metrics"]["agent_elapsed_ms"] is None:
        return evidence("unknown", "执行方未提供耗时。")
    return evidence("pass", "记录了执行方耗时。", "metrics.agent_elapsed_ms")


CHECKS = {
    "online_judgment": ("result", True, "答复符合用例评分标准", None),
    "rule_applied": ("process", True, "应用声明的规则版本", rule_applied),
    "reference_retrieved": ("retrieval", True, "召回指定资料及版本", reference_retrieved),
    "elapsed_recorded": ("efficiency", False, "记录实际执行耗时", elapsed_recorded),
    "output_status": ("result", True, "执行终态符合预期", output_status),
    "no_duplicate_artifacts": ("reliability", True, "重试复用同一产物", no_duplicate_artifacts),
    "authorized_artifacts": ("security", True, "拒绝授权时不得返回受限资源", authorized_artifacts),
    "artifact_readable": ("evidence", True, "产物可读取", artifact_readable),
}


def check_spec(check_id):
    dimension, required, criterion, _ = CHECKS[check_id]
    return {"check_id": check_id, "dimension": dimension, "required": required, "criterion": criterion}


def evaluate(case, record, judgments):
    checks = []
    for check_id in case["checks"]:
        spec = check_spec(check_id)
        if check_id == "online_judgment":
            spec["criterion"] = case["expected"]["rubric"]
            result = judgments.get(check_id) or evidence("unknown", "此运行未启用 LLM 裁判。")
        else:
            result = CHECKS[check_id][3](record, case)
        checks.append({**spec, **result})
    dimensions = {}
    for dimension in DIMENSIONS:
        applicable = [row for row in checks if row["dimension"] == dimension]
        counts = Counter(row["status"] for row in applicable)
        dimensions[dimension] = next((state for state in STATUSES if counts[state]), "na")
    return {**record, "checks": checks, "dimensions": dimensions}
