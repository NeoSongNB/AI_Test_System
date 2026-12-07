"""Bounded JSON paths for HTTP Agent requests."""

from copy import deepcopy

from .assertions import MISSING, get_value, path_parts
from .store import invalid


MAX_JSON_DEPTH = 64
PRIVATE_FIELDS = {"expected", "expectedbehavior", "expectedoutcome", "checks", "rubric", "rubricrefs",
                  "judges", "judge", "judgeresults", "judgeoutput", "judgeresult", "explainability", "provenance",
                  "referenceanswer", "referenceanswers", "guardfor", "scoringsnapshot"}


def private_field(key):
    return key.lower().replace("_", "").replace("-", "") in PRIVATE_FIELDS


def validate_depth(value):
    pending = [(value, 0)]
    while pending:
        current, depth = pending.pop()
        if isinstance(current, (dict, list)):
            if depth >= MAX_JSON_DEPTH:
                raise ValueError("JSON nesting exceeds 64 levels")
            items = current.values() if isinstance(current, dict) else current
            pending.extend((item, depth + 1) for item in items)


def public_data(value):
    if isinstance(value, dict):
        return {key: public_data(item) for key, item in value.items() if not private_field(key)}
    if isinstance(value, list):
        return [public_data(item) for item in value]
    return value


def mapping_source(path):
    parts = path_parts(path)
    if not (parts in (["session_id"], ["history"])
            or parts[:2] in (["case", "input"], ["case", "context"], ["case", "environment"], ["turn", "input"])):
        raise invalid("请求映射只能读取用例输入、公开上下文、公开环境、当前轮输入、会话 ID 或历史消息。")
    if any(isinstance(part, str) and private_field(part) for part in parts):
        raise invalid("请求映射不能读取评分字段。")
    return parts


def set_field(body, path, value):
    parts = path_parts(path)
    if (not parts or not isinstance(parts[0], str) or any(
        (type(part) is int and part >= 100) or (isinstance(part, str) and private_field(part))
        for part in parts
    )):
        raise invalid("请求目标必须是公开对象字段，数组索引须小于 100。")
    cursor = body
    for index, part in enumerate(parts):
        if isinstance(cursor, list) and type(part) is int:
            cursor.extend([MISSING] * max(0, part + 1 - len(cursor)))
            item = cursor[part]
        elif isinstance(cursor, dict) and isinstance(part, str):
            item = cursor.get(part, MISSING)
        else:
            raise invalid("请求字段路径与现有对象或数组冲突。")
        if index == len(parts) - 1:
            if item is not MISSING:
                raise invalid("请求字段路径重复。")
            cursor[part] = deepcopy(value)
        else:
            if item is MISSING:
                cursor[part] = [] if type(parts[index + 1]) is int else {}
            cursor = cursor[part]


def fill_array(value):
    if isinstance(value, dict):
        return {key: fill_array(item) for key, item in value.items()}
    if isinstance(value, list):
        return [fill_array(item) for item in value]
    return None if value is MISSING else value


def request_body(config, context):
    validate_depth(context)
    body = deepcopy(config["static_fields"])
    for target, path in config["input_mapping"].items():
        value = get_value(context, mapping_source(path))
        if value is MISSING:
            raise invalid("请求映射的输入字段不存在。")
        set_field(body, target, public_data(value))
    for target, source in (("session_field", "session_id"), ("history_field", "history")):
        if config[target] is not None:
            set_field(body, config[target], public_data(context[source]))
    return fill_array(body)
