"""Read-only presentation of frozen standards and persisted verdicts.

Nothing here evaluates a check, invokes the Judge, or changes a report status.
"""

import json

from .assertions import MISSING, get_value, observed_parts, path_parts, json_equal
from .checks import CHECKS, check_definition, expected_value
from .store import ApiError


DIMENSION_INFO = {
    "result": ("结果", "最终输出是否达到用例目标？", "输出、轮次、裁判"),
    "retrieval": ("检索", "是否召回所需资料与版本？", "检索事件、文档标识"),
    "evidence": ("证据", "结果能否由实际业务状态或产物核验？", "业务状态、产物、引用"),
    "process": ("流程", "操作、顺序及约束是否符合要求？", "节点、工具、参数和返回"),
    "reliability": ("可靠性", "已观测的重试和重复操作是否符合约束？", "重试、业务状态、重复结果"),
    "efficiency": ("效率", "耗时、Token 和费用是否满足指定要求？", "指标、执行时间"),
    "security": ("权限与安全", "权限及规定的安全行为是否符合检查？", "权限事件、约束、错误"),
}
STATUS_LABELS = {"pass": "通过", "fail": "失败", "unknown": "证据不足", "na": "不适用"}
METHOD_LABELS = {"equals": "等于", "exists": "存在性", "contains": "包含", "not_contains": "不包含",
                 "lte": "小于等于", "gte": "大于等于", "length_equals": "长度等于", "judge": "LLM Judge",
                 "legacy": "内置规则"}
MAX_PREVIEW = 4096


def value_state(value, state="observed", *, preview=False):
    if value is MISSING:
        return {"state": state}
    if preview:
        serialized = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if len(serialized.encode("utf-8")) > MAX_PREVIEW:
            return {"state": state, "preview": serialized[:1000], "truncated": True}
    return {"state": state, "value": value}


def target_for(spec, case=None, legacy=False):
    kind = spec.get("type")
    if legacy and kind != "judge":
        keys = {"output_status": "status", "reference_retrieved": "document_id"}
        key = keys.get(spec["check_id"])
        if case is not None and key in case.get("expected", {}):
            value = case["expected"][key]
            if key == "document_id":
                value = {"document_id": value, "document_version": case["expected"].get("document_version")}
            return {"kind": "legacy", "state": "known", "value": value}
        return {"kind": "legacy", "state": "not_required"}
    if kind == "judge":
        result = {"kind": "rubric", "state": "known", "rubric": spec.get("criterion", "")}
        if "expected" not in spec and "expected_ref" not in spec:
            return result
    else:
        result = {"kind": {"exists": "exists", "length_equals": "length"}.get(kind, "value")}
    if "expected_ref" in spec:
        result["reference"] = spec["expected_ref"]
    if case is not None:
        try:
            value = expected_value(spec, case)
        except (KeyError, ApiError, TypeError):
            value = MISSING
    elif "expected_ref" in spec:
        value = MISSING
    else:
        value = spec.get("expected", True if kind == "exists" else MISSING)
    result.update(value_state(value, "known" if value is not MISSING else "unavailable"))
    return result


def describe_check(spec, case=None, legacy=False):
    identity = spec["check_id"]
    metadata = ((case or {}).get("explainability", {}).get("checks", {}).get(identity, {}))
    name = metadata.get("name") or (CHECKS[identity][2] if legacy and identity in CHECKS else None)
    source = spec.get("source")
    if legacy and identity == "output_status":
        source = "output.status"
    elif legacy and identity == "elapsed_recorded":
        source = "metrics.agent_elapsed_ms"
    return {"check_id": identity, "name": name, "purpose": metadata.get("purpose"),
            "metadata_origin": "authored" if metadata else "builtin" if name else "missing",
            "dimension": spec.get("dimension"), "type": spec.get("type", "legacy"), "source": source,
            "required": spec.get("required", False), "applicable": spec.get("applicable", True),
            "applicability_reason": metadata.get("applicability_reason"),
            "criterion": spec.get("criterion") if spec.get("criterion") != source else None,
            "target": target_for(spec, case, legacy)}


def context_for(case):
    keys = ("case_id", "case_version", "title", "description", "input", "turns", "expected", "tags", "enabled")
    context = {key: case[key] for key in keys if key in case}
    context["scenario_goal"] = case.get("explainability", {}).get("scenario_goal")
    context["checks"] = [describe_check(check_definition(check, case), case, isinstance(check, str))
                         for check in case.get("checks", [])]
    return context


def historical_context(row):
    """No snapshot: only show facts saved in this historical result."""
    context = {key: row[key] for key in ("case_id", "case_version", "title", "input") if key in row}
    if "case_turns" in row:
        context["turns"] = row["case_turns"]
    context["checks"] = [describe_check(check, legacy="type" not in check) for check in row.get("checks", [])]
    return context


def unobserved(record, parts):
    root = parts[0]
    obs = record.get("observation", {})
    if root in {"trace", "business_state", "artifacts"} and obs.get(root) is False:
        return True
    if root == "output" or root == "turns" and record.get("source") != "external_http":
        if obs.get("input_output") is False:
            return True
    if root == "metrics" and parts[1:] in (["agent_tokens"], ["agent_cost"]):
        return obs.get("token_usage" if parts[1] == "agent_tokens" else "cost") is False
    if root == "turns" and len(parts) >= 3 and parts[2] == "output":
        turn = get_value(record, parts[:2])
        return isinstance(turn, dict) and turn.get("observed_output") is False
    return False


def resolve(record, reference):
    """Resolve a single persisted value; distinguish explicit non-observation from absence."""
    if not isinstance(reference, str):
        return {"state": "unavailable"}
    if reference.startswith("trace:"):
        if record.get("observation", {}).get("trace") is False:
            return {"state": "unobserved"}
        event = next((event for event in record.get("trace", []) if event["id"] == reference[6:]), MISSING)
        if event is MISSING:
            return {"state": "missing" if "trace" in record else "unavailable"}
        return {**value_state(event, preview=True), "trace_event_id": event["id"], "trace_seq": event["seq"],
                "span_ref": record.get("trace_event_refs", {}).get(event["id"])}
    try:
        parts = path_parts(reference)
        if not parts:
            return {"state": "unavailable"}
        if unobserved(record, parts):
            return {"state": "unobserved"}
        value = observed_parts(record, parts)
        if value is MISSING:
            return {"state": "missing" if parts[0] in record else "unavailable"}
        result = value_state(value, preview=True)
        if isinstance(value, (str, list)):
            result["length"] = len(value)
        if parts[0] == "trace" and len(parts) > 1 and isinstance(parts[1], int):
            event = get_value(record, parts[:2])
            if isinstance(event, dict):
                result.update(trace_event_id=event.get("id"), trace_seq=event.get("seq"))
                span_ref = record.get("trace_event_refs", {}).get(event.get("id"))
                if span_ref:
                    result["span_ref"] = {**span_ref, "field_path": "event" + reference.split("]", 1)[1]}
        if parts[0] == 'trace_spans' and len(parts) > 1 and isinstance(parts[1], int):
            span = get_value(record, parts[:2])
            if isinstance(span, dict) and span.get('trace_ref'):
                field = reference.split(']', 1)[1].lstrip('.')
                result['span_ref'] = {**span['trace_ref'], 'field_path': field}
        return result
    except (ApiError, ValueError, TypeError, KeyError, IndexError):
        return {"state": "unavailable"}


def project_check(check, row, description):
    result = {**description, "status": check.get("status"), "reason": check.get("reason"),
              "evidence_refs": check.get("evidence_refs", [])}
    for key in ("score", "usage"):
        if key in check:
            result[key] = check[key]
    source = description.get("source")
    if check.get("status") == "na":
        actual = {"state": "not_applicable"}
    elif source:
        actual = resolve(row, source)
        if description.get("type") == "exists":
            if actual["state"] == "observed":
                actual["exists"] = True
            elif actual["state"] == "missing":
                try:
                    parts = path_parts(source)
                    parent = observed_parts(row, parts[:-1]) if len(parts) > 1 else MISSING
                    if isinstance(parent, dict) and isinstance(parts[-1], str) or isinstance(parent, list) and isinstance(parts[-1], int):
                        actual["exists"] = False
                except (ApiError, TypeError, IndexError):
                    pass
    else:
        actual = {"state": "unavailable"}
    result["actual"] = actual
    # The status is already persisted. This describes the comparison without issuing a new verdict.
    if (check.get("status") in {"pass", "fail"} and actual.get("state") == "observed"
            and description["target"].get("state") == "known"
            and check.get("reason") in {"证据满足断言。", "证据不满足断言。"}):
        passed = check["status"] == "pass"
        kind = description.get("type")
        if kind == "equals":
            result["display_reason"] = "实际值与预期值一致。" if passed else "实际值与预期值不一致。"
            left, right = description["target"].get("value"), actual.get("value")
            if not passed and isinstance(left, dict) and isinstance(right, dict):
                different = [key for key in sorted(left.keys() | right.keys())
                             if key not in left or key not in right or not json_equal(left[key], right[key])]
                if different:
                    result["display_reason"] += "差异字段：" + "、".join(different[:5]) + ("等。" if len(different) > 5 else "。")
        elif kind in {"lte", "gte", "length_equals", "contains", "not_contains"}:
            result["display_reason"] = "实际证据满足所声明的比较条件。" if passed else "实际证据不满足所声明的比较条件。"
    # Keep evidence previews lightweight; full data remains in the original row.
    result["evidence"] = [{"ref": ref, **{key: item for key, item in resolve(row, ref).items()
                                           if key in {"state", "trace_event_id", "trace_seq", "span_ref"}}}
                          for ref in result["evidence_refs"]]
    return result


def project_attempt(row, context):
    descriptions = {check["check_id"]: check for check in context.get("checks", [])}
    return {"repeat_index": row.get("repeat_index", 0), "checks": [
        project_check(check, row, descriptions.get(check["check_id"]) or describe_check(check, legacy="type" not in check))
        for check in row.get("checks", [])]}


def preview_suite(suite):
    cases, warnings = [], []
    for case in suite["cases"]:
        context = context_for(case)
        metadata = case.get("explainability", {}).get("checks", {})
        if not case.get("description") and not context.get("scenario_goal"):
            warnings.append({"case_id": case["case_id"], "path": "description", "message": "未填写业务场景描述。"})
        for check in context["checks"]:
            info = metadata.get(check["check_id"], {})
            if not info.get("name") or not info.get("purpose"):
                warnings.append({"case_id": case["case_id"], "check_id": check["check_id"],
                                 "path": "explainability.checks." + check["check_id"], "message": "缺少检查名称或评测目的。"})
        cases.append(context)
    return {"suite_id": suite["suite_id"], "suite_version": suite["suite_version"], "title": suite["title"],
            "cases": cases, "warnings": warnings}


def scoring_signature(case, spec):
    # Resolve references before comparing; changing only their target invalidates old descriptions.
    legacy = isinstance(spec, str)
    definition = check_definition(spec, case)
    target = target_for(definition, case, legacy)
    return {"definition": definition, "target": target,
            "legacy_expected": case.get("expected") if legacy else None}


def inherit_metadata(before, after):
    old = before.get("explainability")
    if old is None:
        return
    first = {check_definition(item, before)["check_id"]: item for item in before["checks"]}
    second = {check_definition(item, after)["check_id"]: item for item in after["checks"]}
    inherited = {key: value for key, value in old.items() if key != "checks"}
    if "checks" in old:
        inherited["checks"] = {key: value for key, value in old["checks"].items()
                               if key in first and key in second and json_equal(
                                   scoring_signature(before, first[key]), scoring_signature(after, second[key]))}
    after["explainability"] = inherited
