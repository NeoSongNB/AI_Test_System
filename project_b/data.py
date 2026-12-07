"""Versioned suite and case definitions."""

import re

from .assertions import json_value, normalize_assertion
from .checks import CHECKS, DIMENSIONS, check_definition
from .store import ApiError, invalid


SCOPES = ("end_to_end", "process")
CASE_TYPES = ("good", "bad", "challenge")
CLASSIFICATION = ("scenario", "evaluation_scope", "case_type", "tags")
SUITE_FIELDS = ("suite_id", "suite_version", "title", "description", "domain", *CLASSIFICATION)


def classification(payload):
    scope = payload.get("evaluation_scope", "end_to_end")
    kind = payload.get("case_type", "good")
    tags = payload.get("tags", [])
    if scope not in SCOPES or kind not in CASE_TYPES:
        raise invalid("评测范围须为 end_to_end 或 process，样本类型须为 good、bad 或 challenge。")
    if not isinstance(tags, list) or len(tags) > 32 or not all(text(tag) for tag in tags):
        raise invalid("tags 须为最多 32 个非空文本的列表。")
    return {"scenario": description(payload.get("scenario", payload.get("domain", "")), "业务场景"),
            "evaluation_scope": scope, "case_type": kind, "tags": list(dict.fromkeys(tag.strip() for tag in tags))}


def structured_field(payload, key, default, limit, expected_type=None):
    value = payload.get(key, default)
    if expected_type is not None and not isinstance(value, expected_type):
        raise invalid(f"{key} 须为 JSON 对象。")
    json_value(value, limit, key)
    return value


def text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 512


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value) is not None



def version_id(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,8}", value) is not None


def validate_suite_id(value):
    if not identifier(value) or len(value) > 48:
        raise invalid("测试集 ID 须为 1–48 个小写字母、数字、短横线或下划线。")


def description(value, label):
    if not isinstance(value, str) or len(value) > 4000:
        raise invalid(f"{label} 须为不超过 4000 字符的文本。")
    return value.strip()


def normalize_explainability(value, checks, case_id):
    """Optional evaluator-only metadata, separate from scoring rules."""
    def reject(path, message):
        raise ApiError(422, "INVALID_REQUEST", message,
                       {"violations": [{"case_id": case_id, "path": path, "message": message}]})

    def clean_text(value, path, limit):
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
            reject(path, f"须为 1–{limit} 字符的非空文本。")
        return value.strip()

    if not isinstance(value, dict) or value.keys() - {"version", "scenario_goal", "checks"}:
        reject("explainability", "解释元数据须为受支持的对象。")
    if value.get("version") != "1":
        reject("explainability.version", "解释元数据版本须为字符串 1。")
    result = {"version": "1"}
    if "scenario_goal" in value:
        result["scenario_goal"] = clean_text(value["scenario_goal"], "explainability.scenario_goal", 1000)
    if "checks" in value:
        rows = value["checks"]
        definitions = {check_definition(check)["check_id"]: check_definition(check) for check in checks}
        if not isinstance(rows, dict) or len(rows) > 50:
            reject("explainability.checks", "检查描述须为最多 50 项的对象。")
        result["checks"] = {}
        for identity, row in rows.items():
            path = "explainability.checks." + str(identity)
            if identity not in definitions:
                reject(path, "检查描述引用了不存在的检查 ID。")
            if not isinstance(row, dict) or row.keys() - {"name", "purpose", "applicability_reason"}:
                reject(path, "检查描述包含不支持的字段。")
            if "applicability_reason" in row and definitions[identity].get("applicable") is not False:
                reject(path + ".applicability_reason", "仅显式不适用的检查可填写排除原因。")
            result["checks"][identity] = {
                key: clean_text(item, path + "." + key, {"name": 120, "purpose": 1000,
                                                         "applicability_reason": 500}[key])
                for key, item in row.items()}
    json_value(result, 64 * 1024, "explainability")
    return result


def normalize_suite(payload):
    allowed = {*SUITE_FIELDS, "version", "name", "cases"}
    if not isinstance(payload, dict) or payload.keys() - allowed:
        raise invalid("测试集包含不支持的字段。")
    suite_id, cases = payload.get("suite_id"), payload.get("cases")
    validate_suite_id(suite_id)
    version = payload.get("suite_version", payload.get("version", "1"))
    if not version_id(version) or ("version" in payload and payload["version"] != version):
        raise invalid("测试集版本须为正整数字符串。")
    title = payload.get("title", payload.get("name"))
    if not text(title) or ("name" in payload and payload["name"] != title):
        raise invalid("测试集须提供有效名称。")
    if not isinstance(cases, list) or len(cases) > 50:
        raise invalid("测试集最多包含 50 道用例。")
    case_rows = [normalize_case(case) for case in cases]
    if len({case["case_id"] for case in case_rows}) != len(case_rows):
        raise invalid("同一测试集版本的用例 ID 须唯一。")
    return {"suite_id": suite_id, "suite_version": version, "title": title.strip(),
            "description": description(payload.get("description", ""), "description"),
            "domain": description(payload.get("domain", ""), "domain"), "workflow": "agent-" + suite_id,
            **classification(payload),
            "cases": [{**case, "input_ref": f"{suite_id}@{version}/{case['case_id']}"} for case in case_rows]}


def normalize_case(case):
    required = {"case_id", "title"}
    optional = {"description", "input", "turns", "expected", "checks", "tags", "enabled",
                "rubric", "guard_for", "case_version", "explainability", *CLASSIFICATION,
                "context", "environment", "expected_behavior", "expected_outcome", "rubric_refs", "provenance"}
    if not isinstance(case, dict) or required - case.keys() or case.keys() - required - optional:
        raise invalid("用例缺少 case_id 或 title，或包含不支持的字段。")
    identity, title = case["case_id"], case["title"]
    version = case.get("case_version", "1")
    if not identifier(identity) or not text(title) or not version_id(version):
        raise invalid("须提供有效的用例 ID、标题和版本。")
    question, turns = case.get("input"), case.get("turns", [])
    if not isinstance(turns, list) or len(turns) > 20 or any(
        not isinstance(turn, dict) or not turn for turn in turns
    ):
        raise invalid("turns 须为最多 20 个非空输入对象。")
    if "input" not in case and not turns:
        raise invalid("用例须提供单轮 input 或多轮 turns。")
    if isinstance(question, str) and (not question.strip() or len(question) > 12_000):
        raise invalid("文本 input 须为 1–12000 字符。")
    json_value(question, 64 * 1024, "input")
    json_value(turns, 128 * 1024, "turns")

    expected = case.get("expected", {})
    if not isinstance(expected, dict):
        raise invalid("expected 须为 JSON 对象。")
    json_value(expected, 64 * 1024, "expected")
    if "rubric" in case:
        rubric = case["rubric"]
        if not isinstance(rubric, str) or not 1 <= len(rubric.strip()) <= 4000:
            raise invalid("rubric 须为 1–4000 字符的文本。")
        expected = {**expected, "rubric": rubric.strip()}

    checks = case.get("checks", ["online_judgment", "elapsed_recorded"] if "rubric" in expected else [])
    if not isinstance(checks, list) or len(checks) > 50:
        raise invalid("checks 须为最多 50 个检查项。")
    clean_checks = []
    requirements = {"output_status": {"status"},
                    "reference_retrieved": {"document_id", "document_version"}}
    for check in checks:
        if isinstance(check, dict):
            spec = normalize_assertion(check, expected, DIMENSIONS, identifier)
            clean_checks.append({key: value for key, value in spec.items() if key != "expected_value"})
        elif isinstance(check, str) and check in CHECKS:
            if check == "online_judgment":
                rubric = expected.get("rubric")
                if not isinstance(rubric, str) or not 1 <= len(rubric.strip()) <= 4000:
                    raise invalid("语义检查须提供有效的 rubric。")
            if any(not text(expected.get(key)) for key in requirements.get(check, ())):
                raise invalid("检查项缺少对应的预期值或评分标准。")
            clean_checks.append(check)
        else:
            raise invalid("checks 须使用声明式断言或已支持的检查 ID。")
    ids = [check_definition(check)["check_id"] for check in clean_checks]
    if len(set(ids)) != len(ids):
        raise invalid("检查项 ID 须唯一。")
    guards = case.get("guard_for", ["online_judgment"] if "online_judgment" in clean_checks else [])
    if not isinstance(guards, list) or not all(isinstance(key, str) and key in ids for key in guards):
        raise invalid("guard_for 只能引用用例自己的检查项。")
    tags, enabled = case.get("tags", []), case.get("enabled", True)
    if not isinstance(tags, list) or len(tags) > 32 or not all(text(tag) for tag in tags) or type(enabled) is not bool:
        raise invalid("tags 须为文本列表，enabled 须为布尔值。")
    environment = structured_field(case, "environment", {}, 64 * 1024, dict)
    if "public" in environment and not isinstance(environment["public"], dict):
        raise invalid("environment.public 须为 JSON 对象。")
    refs = case.get("rubric_refs", [])
    if not isinstance(refs, list) or len(refs) > 20 or any(
        not isinstance(ref, dict) or set(ref) != {"rule_version_id"} or not identifier(ref["rule_version_id"])
        for ref in refs
    ) or len({ref["rule_version_id"] for ref in refs}) != len(refs):
        raise invalid("rubric_refs 须为唯一的 {rule_version_id} 引用列表，最多 20 项。")
    result = {"case_id": identity, "case_version": version, "title": title.strip(),
            "description": description(case.get("description", ""), "description"),
            "input": question, "turns": turns, "expected": expected, "checks": clean_checks,
            **classification(case), "enabled": enabled, "guard_for": guards,
            "context": structured_field(case, "context", {}, 64 * 1024, dict),
            "environment": environment,
            "expected_behavior": structured_field(case, "expected_behavior", None, 64 * 1024),
            "expected_outcome": structured_field(case, "expected_outcome", None, 64 * 1024),
            "rubric_refs": refs, "provenance": structured_field(case, "provenance", {}, 64 * 1024, dict)}
    if "explainability" in case:
        result["explainability"] = normalize_explainability(case["explainability"], clean_checks, identity)
    return result


def suite_metadata(suite):
    keys = ("suite_id", "suite_version", "workflow", "title", "description", "domain", "created_at", "updated_at")
    return {**{key: suite[key] for key in keys}, **classification(suite),
            "lifecycle": suite.get("lifecycle", "legacy"), "published_at": suite.get("published_at"),
            "base_version": suite.get("base_version"), "name": suite["title"], "version": suite["suite_version"],
            "case_count": len(suite["cases"]), "case_ids": [case["case_id"] for case in suite["cases"]]}
