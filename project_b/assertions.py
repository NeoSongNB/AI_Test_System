"""Declarative checks over observable JSON evidence."""

import json
import math
import re

from .store import invalid

MISSING = object()
TYPES = {"exists", "equals", "contains", "not_contains", "lte", "gte", "length_equals", "judge"}
PATH = re.compile(r"(?:[A-Za-z_][\w-]*|\$\B)(?:(?:\.[A-Za-z_][\w-]*)|(?:\[(?:[0-9]{1,6}|\"(?:[^\"\\]|\\.)*\"|\*)\]))*")
TOKEN = re.compile(r"[A-Za-z_][\w-]*|\[(\d+|\"(?:[^\"\\]|\\.)*\"|\*)\]")
RECORD_ROOTS = {"execution", "turns", "output", "trace", "trace_spans", "metrics", "artifacts", "business_state", "observation", "error"}


def json_value(value, limit, field):
    try:
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError) as exc:
        raise invalid(f"{field} 必须是合法 JSON。") from exc
    if len(data) > limit:
        raise invalid(f"{field} 超过 {limit} 字节。")
    return value


def numeric(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def path_parts(path):
    if not isinstance(path, str) or len(path) > 300 or not path:
        raise invalid("检查路径必须是有效的 JSON 路径。")
    normalized = re.sub(r"^turn:(\d{1,6})(?=\.|$)", r"turns[\1]", path)
    # The root is optional for expected references, and explicit for record sources.
    if normalized == "$":
        return []
    if not PATH.fullmatch(normalized):
        raise invalid(f"无效 JSON 路径 {path}。")
    if normalized.startswith("$"):
        normalized = normalized[1:]
    result = []
    for match in TOKEN.finditer(normalized):
        part = match.group(1)
        if part is None:
            result.append(match.group())
        elif part == "*":
            raise invalid("检查路径须定位单个值。")
        else:
            try:
                result.append(json.loads(part) if part.startswith('"') else int(part))
            except ValueError as exc:
                raise invalid("无效 JSON 路径索引。") from exc
    if len(result) > 32:
        raise invalid("检查路径层级超过限制。")
    return result


def get_value(value, parts):
    for part in parts:
        if isinstance(part, int) and isinstance(value, list) and part < len(value):
            value = value[part]
        elif isinstance(part, str) and isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return MISSING
    return value


def observed_parts(record, parts):
    root = parts[0]
    if root == "trace_spans" and len(parts) == 1 and not record.get("trace_spans_complete"):
        return MISSING
    observable = record.get("observation", {})
    if (root in {"trace", "business_state", "artifacts"} and observable.get(root) is False
            or (root == "output" or root == "turns" and record.get("source") != "external_http")
            and observable.get("input_output") is False
            or root == "metrics" and parts[1:] in (["agent_tokens"], ["agent_cost"])
            and observable.get("token_usage" if parts[1] == "agent_tokens" else "cost") is False):
        return MISSING
    if root == "turns" and len(parts) >= 3 and isinstance(parts[1], int) and parts[2] == "output":
        turn = get_value(record, parts[:2])
        if isinstance(turn, dict) and turn.get("observed_output") is False:
            return MISSING
    return get_value(record, parts)


def observed_value(record, path):
    return observed_parts(record, path_parts(path))


def normalize_assertion(spec, expected, dimensions, valid_id):
    required = {"check_id", "dimension", "type", "source", "required"}
    optional = {"expected", "expected_ref", "criterion", "applicable", "image_refs"}
    if required - spec.keys() or spec.keys() - required - optional:
        raise invalid("断言缺少必要字段或包含未知字段。")
    if not valid_id(spec["check_id"]) or spec["dimension"] not in dimensions or type(spec["required"]) is not bool:
        raise invalid("断言 ID、七维维度或 required 无效。")
    kind = spec["type"]
    if not isinstance(kind, str) or kind not in TYPES or type(spec.get("applicable", True)) is not bool:
        raise invalid("断言类型或 applicable 无效。")
    parts = path_parts(spec["source"])
    if not parts or parts[0] not in RECORD_ROOTS:
        raise invalid("source 须引用执行记录的公开证据字段。")
    if "image_refs" in spec:
        refs = spec["image_refs"]
        if kind != "judge" or not isinstance(refs, list) or not 1 <= len(refs) <= 4:
            raise invalid("只有 Judge 可配置 1 至 4 张图片的证据路径。")
        images = [tuple(path_parts(ref)) for ref in refs]
        if (any(not path or path[0] not in {"output", "turns", "artifacts"} for path in images)
                or len(set(images)) != len(images)):
            raise invalid("图片路径须互不重复，并引用执行输出、轮次或产物。")
    supplied = "expected" in spec
    reference = "expected_ref" in spec
    if supplied and reference or (not supplied and not reference and kind not in {"exists", "judge"}):
        raise invalid("断言须指定唯一的 expected 或 expected_ref。")
    target = spec.get("expected", True if kind == "exists" else None)
    if reference:
        parts = path_parts(spec["expected_ref"])
        if parts and parts[0] == "expected" and "expected" not in expected:
            parts = parts[1:]
        target = get_value(expected, parts)
        if target is MISSING:
            raise invalid("expected_ref 未指向已定义的预期值。")
    if kind == "exists" and type(target) is not bool:
        raise invalid("exists 的预期值须为布尔值。")
    if kind in {"lte", "gte"} and not numeric(target):
        raise invalid("数值比较的预期值须为数字。")
    if kind == "length_equals" and (type(target) is not int or target < 0):
        raise invalid("长度比较的预期值须为非负整数。")
    criterion = spec.get("criterion")
    if (kind == "judge" or "criterion" in spec) and (
        not isinstance(criterion, str) or not 1 <= len(criterion.strip()) <= 4000
    ):
        raise invalid("criterion 须为 1–4000 字符的文本。")
    return {**spec, "expected_value": target}


def json_equal(left, right):
    if numeric(left) and numeric(right):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(json_equal(value, right[key]) for key, value in left.items())
    return left == right


def check_value(spec, record, make_evidence):
    source, kind, target = spec["source"], spec["type"], spec["expected_value"]
    actual = observed_value(record, source)
    parts = path_parts(source)
    if actual is MISSING:
        if parts[0] == 'trace_spans' and not record.get('trace_spans_complete'):
            return make_evidence('unknown', 'Trace 未完整采集。')
        if kind == "exists" and len(parts) > 1:
            parent = observed_parts(record, parts[:-1])
            key = parts[-1]
            if (isinstance(parent, dict) and isinstance(key, str)
                    or isinstance(parent, list) and isinstance(key, int)):
                passed = target is False
                parent_path = re.sub(r'(?:\.[A-Za-z_][\w-]*|\[(?:\d+|"(?:[^"\\]|\\.)*")\])$', "", source)
                return make_evidence("pass" if passed else "fail", "已观测容器中没有该字段。", parent_path)
        return make_evidence("unknown", "缺少可核实的字段证据。")
    if kind == "exists":
        passed = target is True
    elif kind == "equals":
        passed = json_equal(actual, target)
    elif actual is None:
        return make_evidence("unknown", "字段值为空，无法判定。", source)
    elif kind in {"contains", "not_contains"}:
        if isinstance(actual, list):
            contained = any(json_equal(item, target) for item in actual)
        elif isinstance(actual, (str, dict)) and isinstance(target, str):
            contained = target in actual
        else:
            return make_evidence("unknown", "字段类型与包含检查不匹配。", source)
        passed = contained == (kind == "contains")
    elif kind in {"lte", "gte"} and numeric(actual):
        passed = actual <= target if kind == "lte" else actual >= target
    elif kind == "length_equals" and isinstance(actual, (str, list)):
        passed = len(actual) == target
    else:
        return make_evidence("unknown", "字段类型与检查不匹配。", source)
    return make_evidence("pass" if passed else "fail",
                         "证据满足断言。" if passed else "证据不满足断言。", source)
