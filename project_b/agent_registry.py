"""Validate and persist immutable HTTP Agent configurations."""

from copy import deepcopy
from ipaddress import ip_address
import re
from urllib.parse import urlsplit

from .settings import setting
from .assertions import json_value, path_parts
from .data import identifier, text, version_id
from .mapping import mapping_source, private_field, set_field, validate_depth
from .store import conflict, invalid, missing, now, read_json, write_json


MODES = ("sync_http", "async_http")
STATES = ("queued", "running", "completed", "failed", "waiting_input")
METRICS = ("agent_elapsed_ms", "agent_tokens", "agent_cost")
CAPABILITIES = ("input_output", "trace", "token_usage", "business_state", "cost", "metrics", "artifacts")
SECRET_REF = re.compile(r"PROJECT_B_AGENT_SECRET_[A-Z0-9_]{1,80}")
PATH_SEGMENT = re.compile(r"[A-Za-z0-9_.~-]+")
CREDENTIAL_FIELDS = {"authorization", "apikey", "password", "accesstoken", "bearertoken", "secret",
                     "secretvalue", "clientsecret", "xapikey", "credential", "credentials"}


def object_fields(value, required=(), optional=()):
    if not isinstance(value, dict) or set(required) - value.keys() or value.keys() - set(required) - set(optional):
        raise invalid("Agent 配置缺少必填字段或包含不支持的字段。")
    return value


def selected(value, options, field):
    if value not in options:
        raise invalid(f"{field} 的值不受支持。")
    return value


def integer(value, minimum, maximum, field):
    if type(value) is not int or not minimum <= value <= maximum:
        raise invalid(f"{field} 须为 {minimum}–{maximum} 的整数。")
    return value


def endpoint_path(value, task=False):
    if not isinstance(value, str) or not value.startswith("/") or len(value) > 500:
        raise invalid("接口 path 必须是以 / 开头的固定相对路径。")
    parts = value.split("/")[1:]
    if parts and parts[-1] == "":
        parts.pop()
    if (task and parts.count("{task_id}") != 1) or any(
        (part != "{task_id}" or not task) and (not PATH_SEGMENT.fullmatch(part) or part in (".", ".."))
        for part in parts
    ):
        raise invalid("接口 path 只能包含普通路径段；异步查询应包含一个独立的 {task_id} 路径段。")
    return value


def base_url(value):
    if not isinstance(value, str) or not re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]+/?", value):
        raise invalid("base_url 须为 HTTP 或 HTTPS origin，可包含端口。")
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError as exc:
        raise invalid("base_url 主机或端口无效。") from exc
    if not host or parsed.netloc.endswith(":") or port == 0:
        raise invalid("base_url 主机或端口无效。")
    try:
        ip_address(host)
    except ValueError:
        labels = host.rstrip(".").split(".")
        if (":" in host or "[" in parsed.netloc or len(host) > 253
                or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):
            raise invalid("base_url 主机名无效。")
    return parsed._replace(path="")


def auth_config(value):
    settings = object_fields(value, ("type",), ("secret_ref", "header"))
    kind = selected(settings["type"], ("none", "bearer_env", "api_key_env"), "auth.type")
    ref, header = settings.get("secret_ref"), settings.get("header")
    if kind == "none":
        if ref is not None or header is not None:
            raise invalid("无需鉴权时不能设置 secret_ref 或 header。")
        return {"type": kind, "secret_ref": None}
    if not isinstance(ref, str) or not SECRET_REF.fullmatch(ref):
        raise invalid("secret_ref 须引用 PROJECT_B_AGENT_SECRET_ 前缀的环境变量。")
    if kind == "bearer_env":
        if header is not None:
            raise invalid("Bearer 统一使用 Authorization 请求头。")
        return {"type": kind, "secret_ref": ref}
    header = "X-API-Key" if header is None else header
    if (not isinstance(header, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,63}", header)
            or header.lower() in {"host", "connection", "content-type", "content-length", "transfer-encoding",
                                  "accept", "accept-encoding", "trailer", "te", "upgrade", "expect", "proxy-authorization",
                                  "x-project-b-run-id", "x-project-b-trial-id", "x-project-b-trace-id"}):
        raise invalid("API Key 请求头名称无效。")
    return {"type": kind, "secret_ref": ref, "header": header}


def credential(auth):
    if auth["type"] == "none":
        return None
    value = setting(auth["secret_ref"])
    if not re.fullmatch(r"[!-~][ -~]{0,2047}", value):
        raise invalid("Agent 凭据环境变量未配置或不符合 HTTP 请求头格式。")
    return value


def validate_static(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if private_field(key) or key.lower().replace("_", "").replace("-", "") in CREDENTIAL_FIELDS:
                raise invalid("static_fields 不允许包含评分字段或凭据。")
            validate_static(item)
    elif isinstance(value, list):
        for item in value:
            validate_static(item)


def request_config(value, session_mode):
    settings = object_fields(value, ("path",), ("method", "static_fields", "input_mapping", "session_field", "history_field"))
    method = selected(settings.get("method", "POST"), ("POST",), "request.method")
    path = endpoint_path(settings["path"])
    static = settings.get("static_fields", {})
    if not isinstance(static, dict):
        raise invalid("static_fields 须为 JSON 对象。")
    json_value(static, 64 * 1024, "static_fields")
    validate_static(static)
    mappings = settings.get("input_mapping", {})
    if not isinstance(mappings, dict) or len(mappings) > 80:
        raise invalid("input_mapping 须为最多 80 项的对象。")
    trial = deepcopy(static)
    sources = []
    for target, source in mappings.items():
        parts = mapping_source(source)
        if parts == ["session_id"] and session_mode != "session_id" or parts == ["history"] and session_mode != "history":
            raise invalid("会话字段须与 session_mode 一致。")
        sources.append(parts)
        set_field(trial, target, None)
    session, history = settings.get("session_field"), settings.get("history_field")
    for target, expected, field in ((session, "session_id", "session_field"), (history, "history", "history_field")):
        if target is not None:
            if session_mode != expected:
                raise invalid("会话字段须与 session_mode 一致。")
            set_field(trial, target, None)
        elif session_mode == expected and [expected] not in sources:
            raise invalid(f"当前会话模式须配置 {field} 或对应请求映射。")
    return {"method": method, "path": path, "static_fields": static, "input_mapping": mappings,
            "session_field": session, "history_field": history}


def response_config(value):
    settings = object_fields(value, (), ("format", "output_path", "answer_path", "success_condition", "evidence"))
    fmt = selected(settings.get("format", "json"), ("json", "text"), "response.format")
    paths = {key: settings.get(key) for key in ("output_path", "answer_path")}
    condition = settings.get("success_condition")
    if condition is not None:
        object_fields(condition, ("path", "equals"))
        path_parts(condition["path"])
    evidence = object_fields(settings.get("evidence", {}), (), (
        "trace_path", "trace_mapping", "metrics_mapping", "artifacts_path", "business_state_path"))
    for path in [*paths.values(), *(evidence.get(key) for key in ("trace_path", "artifacts_path", "business_state_path"))]:
        if path is not None:
            path_parts(path)
    metrics = object_fields(evidence.get("metrics_mapping", {}), (), METRICS)
    trace = evidence.get("trace_mapping")
    if trace is not None:
        object_fields(trace, ("id", "seq", "type", "data"))
        if evidence.get("trace_path") is None:
            raise invalid("配置 trace_mapping 时须提供 trace_path。")
    for path in [*metrics.values(), *(trace or {}).values()]:
        path_parts(path)
    if fmt == "text" and (condition is not None or any(v is not None for v in paths.values()) or evidence):
        raise invalid("纯文本响应直接作为 output.text，不使用 JSON 字段映射。")
    return {"format": fmt, **paths, "success_condition": condition, "evidence": evidence}


def async_config(value):
    settings = object_fields(value, ("task_id_path", "status_path", "status_field", "status_mapping"),
                             ("result_path", "poll_interval_ms", "get_retries", "error_path"))
    for field in ("task_id_path", "status_field"):
        path_parts(settings[field])
    if settings.get("error_path") is not None:
        path_parts(settings["error_path"])
    states = settings["status_mapping"]
    if (not isinstance(states, dict) or len(states) > 64 or not all(text(key) and state in STATES for key, state in states.items())
            or "completed" not in states.values() or "failed" not in states.values()):
        raise invalid("status_mapping 须映射外部状态，至少包含 completed 和 failed。")
    status_path = endpoint_path(settings["status_path"], task=True)
    result_path = settings.get("result_path")
    if result_path is not None:
        endpoint_path(result_path, task=True)
    return {**settings, "status_path": status_path, "result_path": result_path,
            "poll_interval_ms": integer(settings.get("poll_interval_ms", 1000), 10, 60_000, "poll_interval_ms"),
            "get_retries": integer(settings.get("get_retries", 1), 0, 3, "get_retries")}


def has_secret(value, secret):
    if isinstance(value, dict):
        return any(has_secret(key, secret) or has_secret(item, secret) for key, item in value.items())
    if isinstance(value, list):
        return any(has_secret(item, secret) for item in value)
    return isinstance(value, str) and secret in value


def normalize_config(value, identity, version):
    try:
        validate_depth(value)
    except ValueError as exc:
        raise invalid("Agent 配置 JSON 最多支持 64 层嵌套。") from exc
    settings = object_fields(value, ("agent_id", "name", "adapter_type", "base_url", "request"),
                             ("config_version", "auth", "timeout", "session_mode", "response", "capabilities", "async"))
    if not identifier(settings["agent_id"]) or settings["agent_id"] != identity or not text(settings["name"]):
        raise invalid("Agent ID 或名称无效。")
    if settings.get("config_version", version) != version:
        raise invalid("config_version 必须是即将写入的新版本。")
    adapter = selected(settings["adapter_type"], MODES, "adapter_type")
    session_mode = selected(settings.get("session_mode", "stateless"), ("stateless", "session_id", "history"), "session_mode")
    origin = base_url(settings["base_url"])
    auth = auth_config(settings.get("auth", {"type": "none"}))
    timeout = object_fields(settings.get("timeout", {}), (), ("request_timeout_ms", "execution_timeout_ms"))
    request = request_config(settings["request"], session_mode)
    response = response_config(settings.get("response", {}))
    capabilities = settings.get("capabilities", [])
    if not isinstance(capabilities, list) or any(item not in CAPABILITIES for item in capabilities):
        raise invalid("capabilities 含未知观测项。")
    config = {"agent_id": identity, "name": settings["name"].strip(), "config_version": version,
              "adapter_type": adapter, "base_url": origin.geturl(), "auth": auth, "session_mode": session_mode,
              "timeout": {"request_timeout_ms": integer(timeout.get("request_timeout_ms", 30_000), 10, 120_000, "request_timeout_ms"),
                          "execution_timeout_ms": integer(timeout.get("execution_timeout_ms", 60_000), 10, 600_000, "execution_timeout_ms")},
              "request": request, "response": response, "capabilities": sorted(set(capabilities))}
    if adapter == "async_http":
        config["async"] = async_config(settings.get("async"))
        if response["format"] == "text" and config["async"]["result_path"] is None:
            raise invalid("异步纯文本结果须配置独立 result_path。")
    elif "async" in settings:
        raise invalid("同步 Agent 不接受 async 配置。")
    json_value(config, 128 * 1024, "Agent 配置")
    secret = setting(auth["secret_ref"]) if auth["secret_ref"] else None
    if secret and has_secret({key: item for key, item in settings.items() if key != "auth"}, secret):
        raise invalid("配置中发现明文凭据，请使用环境变量引用。")
    return config


def agent_snapshot(config):
    return {**config, "auth": {key: value for key, value in config["auth"].items() if key != "secret_ref"}}


class AgentRegistry:
    def __init__(self, root):
        self.path = root / "agents.json"

    def read(self):
        return read_json(self.path) if self.path.is_file() else {"agents": {}, "receipts": {}}

    def list(self):
        return [self.summary(identity, versions) for identity, versions in sorted(self.read()["agents"].items())]

    @staticmethod
    def summary(identity, versions):
        latest = versions[-1]["config"]
        return {"agent_id": identity, "name": latest["name"], "adapter_type": latest["adapter_type"],
                "latest_version": latest["config_version"]}

    def detail(self, identity):
        versions = self.read()["agents"].get(identity)
        if versions is None:
            raise missing("Agent")
        return {**self.summary(identity, versions), "versions": [
            {"config_version": row["config"]["config_version"], "created_at": row["created_at"]}
            for row in reversed(versions)
        ]}

    def config(self, identity, version):
        if not identifier(identity) or not version_id(version):
            raise invalid("Agent ID 或版本无效。")
        versions = self.read()["agents"].get(identity, [])
        index = int(version) - 1
        if index >= len(versions):
            raise missing("Agent 配置版本")
        return versions[index]["config"]

    def save(self, payload, identity, key, digest):
        data = self.read()
        receipt = data["receipts"].get(key)
        if receipt is not None:
            if receipt["digest"] != digest:
                raise conflict("IDEMPOTENCY_CONFLICT", "该 Idempotency-Key 已用于不同的 Agent 写入。")
            return 201, receipt["body"]
        new = identity is None
        if new:
            identity = payload.get("agent_id") if isinstance(payload, dict) else None
            if not identifier(identity):
                raise invalid("Agent ID 无效。")
        versions = data["agents"].get(identity)
        if new and versions is not None:
            raise conflict("AGENT_EXISTS", "Agent 已存在，请创建新配置版本。")
        if not new and versions is None:
            raise missing("Agent")
        if versions is None:
            versions = data["agents"][identity] = []
        version = str(len(versions) + 1)
        config = normalize_config(payload, identity, version)
        versions.append({"config": config, "created_at": now()})
        body = self.summary(identity, versions)
        data["receipts"][key] = {"digest": digest, "body": body}
        write_json(self.path, data)
        return 201, body
