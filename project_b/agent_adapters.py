"""Prepare, submit, wait for, and collect outcomes from an HTTP Agent."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from time import monotonic, sleep

from .agent_http import AgentError, AgentTransport
from .agent_registry import METRICS, PATH_SEGMENT
from .assertions import MISSING, get_value, json_equal, json_value, path_parts
from .mapping import request_body
from .records import normalize_artifacts, normalize_trace, quantity
from .store import ApiError


def extract(data, path):
    return get_value(data, path_parts(path)) if path is not None else MISSING


def redact(data, secret):
    if not secret:
        return data
    if isinstance(data, str):
        return data.replace(secret, "[REDACTED]")
    if isinstance(data, list):
        return [redact(item, secret) for item in data]
    if isinstance(data, dict):
        return {key: redact(item, secret) for key, item in data.items() if secret not in key}
    return data


@dataclass
class ExecutionResult:
    output: object = MISSING
    answer: str | None = None
    trace: list | None = None
    raw_trace: object = MISSING
    metrics: dict = field(default_factory=dict)
    artifacts: list | None = None
    business_state: object = MISSING
    issues: dict = field(default_factory=dict)
    error: AgentError | None = None


class BaseAgentAdapter(ABC):
    def __init__(self, config, secret, deadline, submitted, trace_headers=None):
        self.config = config
        self.secret = secret
        self.deadline = deadline
        self.transport = AgentTransport(config, secret, deadline, trace_headers)
        self.submitted = submitted
        self.task_id = None
        self.external_status = None

    def prepare(self, context):
        try:
            return request_body(self.config["request"], context)
        except (ApiError, ValueError) as exc:
            raise AgentError("INPUT_MAPPING_ERROR", "无法从公开输入构造 Agent 请求。") from exc

    @abstractmethod
    def submit(self, request):
        raise NotImplementedError

    @abstractmethod
    def wait(self, submission):
        raise NotImplementedError

    def optional(self, data, path, validate, field_name, result):
        value = extract(data, path)
        if value is MISSING:
            if path is not None:
                result.issues[field_name] = "响应未提供映射字段。"
            return MISSING
        try:
            return validate(redact(value, self.secret))
        except (ApiError, TypeError):
            result.issues[field_name] = "响应证据格式无效。"
            return MISSING

    def collect(self, response):
        settings = self.config["response"]
        data = response.data
        if settings["format"] == "text":
            output = {"text": redact(data, self.secret)}
        elif settings["output_path"] is None:
            output = redact(data, self.secret)
        else:
            output = extract(data, settings["output_path"])
            if output is not MISSING:
                output = redact(output, self.secret)
        result = ExecutionResult(output=output)
        condition = settings["success_condition"]
        if condition:
            success = extract(data, condition["path"])
            if success is MISSING:
                result.error = AgentError("OUTPUT_MAPPING_ERROR", "响应缺少配置的成功判定字段。",
                                          uncertain=self.task_id is None)
            elif not json_equal(success, condition["equals"]):
                result.error = AgentError("AGENT_RESULT_FAILED", "Agent 响应未满足成功条件。")
        if output is MISSING:
            result.error = result.error or AgentError("OUTPUT_MAPPING_ERROR", "响应缺少配置的输出字段。",
                                                     uncertain=self.task_id is None)
        else:
            try:
                json_value(output, 128 * 1024, "output")
            except ApiError:
                result.output = MISSING
                result.error = AgentError("OUTPUT_TOO_LARGE", "映射后的输出超过 128 KiB。")
        answer = extract(data, settings["answer_path"])
        if isinstance(answer, str) and len(answer) <= 16_000:
            result.answer = redact(answer, self.secret)
        options = settings["evidence"]
        trace = self.optional(data, options.get("trace_path"), lambda value: map_trace(value, options),
                              "trace", result)
        result.trace = None if trace is MISSING else trace
        if result.trace is not None and options.get("trace_mapping"):
            try:
                result.raw_trace = json_value(extract(data, options.get("trace_path")), 256 * 1024, "raw_trace")
            except ApiError:
                result.issues["raw_trace"] = "原始轨迹超出 256 KiB，已保留映射后的事件。"

        artifacts = self.optional(data, options.get("artifacts_path"), normalize_artifacts, "artifacts", result)
        result.artifacts = None if artifacts is MISSING else artifacts
        result.business_state = self.optional(data, options.get("business_state_path"),
                                              lambda value: json_value(value, 128 * 1024, "business_state"),
                                              "business_state", result)
        if result.business_state is None:
            result.business_state = MISSING
        metrics = options.get("metrics_mapping", {})
        for key in METRICS:
            value = self.optional(data, metrics.get(key), lambda value: quantity(value, key, key != "agent_cost"),
                                  key, result)
            result.metrics[key] = None if value is MISSING else value
        return result


def map_trace(value, options):
    fields = options.get("trace_mapping")
    if fields and isinstance(value, list) and len(value) <= 500:
        value = [{key: extract(event, path) for key, path in fields.items()} for event in value]
    return normalize_trace(value)


class SyncHttpAdapter(BaseAgentAdapter):
    def submit(self, request):
        return self.transport.request("POST", self.config["request"]["path"], request, self.config["response"]["format"])

    def wait(self, submission):
        return submission


class AsyncHttpAdapter(BaseAgentAdapter):
    def submit(self, request):
        options = self.config["async"]
        response = self.transport.request("POST", self.config["request"]["path"], request)
        identity = extract(response.data, options["task_id_path"])
        if type(identity) is int:
            identity = str(identity)
        if (not isinstance(identity, str) or len(identity) > 256 or not PATH_SEGMENT.fullmatch(identity)
                or identity in (".", "..")):
            raise AgentError("TASK_ID_MAPPING_ERROR", "提交响应缺少可用的任务 ID。", uncertain=True)
        self.task_id = redact(identity, self.secret)
        self.submitted(self.task_id)
        return identity

    def pause(self):
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise AgentError("AGENT_EXECUTION_TIMEOUT", "等待外部任务超过执行时限。")
        sleep(min(seconds, self.config["async"]["poll_interval_ms"] / 1000))

    def get(self, template, task_id, fmt="json"):
        path = template.replace("{task_id}", task_id)
        retries = self.config["async"]["get_retries"]
        for attempt in range(retries + 1):
            if monotonic() >= self.deadline:
                raise AgentError("AGENT_EXECUTION_TIMEOUT", "等待外部任务超过执行时限。")
            try:
                return self.transport.request("GET", path, fmt=fmt)
            except AgentError as exc:
                if not exc.retryable or attempt == retries:
                    raise
                self.pause()

    def wait(self, submission):
        options = self.config["async"]
        while True:
            response = self.get(options["status_path"], submission)
            raw = extract(response.data, options["status_field"])
            if type(raw) is int:
                raw = str(raw)
            status = options["status_mapping"].get(raw) if isinstance(raw, str) else None
            self.external_status = redact(raw[:512], self.secret) if isinstance(raw, str) else None
            if status is None:
                raise AgentError("STATUS_MAPPING_ERROR", "外部任务状态缺失或未配置映射。")
            if status == "waiting_input":
                raise AgentError("INTERACTION_REQUIRED", "外部任务需要人工交互。")
            if status == "failed":
                value = extract(response.data, options.get("error_path"))
                details = redact(value, self.secret) if value is not MISSING else None
                try:
                    json_value(details, 4096, "external_error")
                except ApiError:
                    details = {"truncated": True}
                raise AgentError("AGENT_TASK_FAILED", "外部任务报告失败。", details=details)
            if status == "completed":
                if options["result_path"] is None:
                    return response
                return self.get(options["result_path"], submission, self.config["response"]["format"])
            self.pause()


ADAPTERS = {"sync_http": SyncHttpAdapter, "async_http": AsyncHttpAdapter}
