
"""Evidence-based checks for submitted execution records."""

from .assertions import check_value, get_value, path_parts
from .trace_integration import sdk_events

DIMENSIONS = ("result", "retrieval", "evidence", "process", "reliability", "efficiency", "security")
STATUSES = ("fail", "unknown", "pass", "na")
EVALUATOR_VERSION = "project-b-phase1-1"


def evidence(status, reason, *refs):
    return {"status": status, "reason": reason, "evidence_refs": list(refs)}


def assessed(condition, passing, failing, *refs):
    return evidence("pass" if condition else "fail", passing if condition else failing, *refs)


def events(record, event_type):
    http = [(item['data'], f"trace:{item['id']}") for item in record['trace'] if item['type'] == event_type]
    # SDK evidence is independently addressable by a rubric using trace_spans.
    return http or sdk_events(record, event_type)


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
    matches = matching_documents(record, case["expected"])
    if not matches and not record.get("observation", {}).get("trace") and record.get("trace_spans_complete") is False:
        return evidence("unknown", "Trace 未完整采集，无法排除未观测到的召回结果。", *refs)
    return assessed(bool(matches),
                    "命中指定版本的参考资料。", "召回结果缺少指定版本的参考资料。", *refs)


def output_status(record, case):
    if record["error"]:
        return evidence("fail", "应用未完成预期执行步骤。", "error")
    output = record["output"]
    value = output.get("status") if isinstance(output, dict) else None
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



def check_definition(check, case=None):
    if isinstance(check, str):
        spec = check_spec(check)
        if check == "online_judgment":
            spec.update(type="judge", source="output.text")
            if case is not None:
                spec["criterion"] = case["expected"]["rubric"]
        return spec
    return {**check, "criterion": check.get("criterion", check["source"])}


def check_definitions(case):
    return [check_definition(check, case) for check in case["checks"]]


def expected_value(spec, case):
    if "expected_ref" not in spec:
        return spec.get("expected", True if spec["type"] == "exists" else None)
    parts = path_parts(spec["expected_ref"])
    if parts and parts[0] == "expected" and "expected" not in case["expected"]:
        parts = parts[1:]
    return get_value(case["expected"], parts)


def combine(statuses):
    present = set(statuses)
    return next((status for status in STATUSES if status in present), "na")



def evaluate(case, record, judgments):
    results = {}
    definitions = [(definition, check_definition(definition, case)) for definition in case["checks"]]
    for definition, spec in sorted(definitions, key=lambda item: item[1].get("type") == "judge"):
        check_id, kind = spec["check_id"], spec.get("type")
        if spec.get("applicable") is False:
            result = evidence("na", "此用例将该检查标为不适用。")
        elif kind == "judge":
            result = judgments(spec) if callable(judgments) else judgments.get(check_id)
            result = result or evidence("unknown", "此运行未启用 LLM 裁判。")
        elif isinstance(definition, str):
            result = CHECKS[check_id][3](record, case)
        else:
            target = expected_value(spec, case)
            result = check_value({**spec, "expected_value": target}, record, evidence)
        results[check_id] = {**spec, **result}
    checks = [results[spec["check_id"]] for _, spec in definitions]
    rules = [check for check in checks if check.get("type") != "judge"]
    judges = [check for check in checks if check.get("type") == "judge"]
    dimensions = {dimension: combine(row["status"] for row in checks if row["dimension"] == dimension)
                  for dimension in DIMENSIONS}
    return {**record, "checks": checks, "rule_results": rules, "judge_results": judges,
            "dimensions": dimensions, "case_status": combine(dimensions.values())}
