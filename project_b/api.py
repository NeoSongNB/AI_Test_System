
"""HTTP endpoints mounted on the existing localhost workbench."""

import json
import re
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import parse_qs

from . import online_api, attribution_api, evaluator_api, iteration_api
from .case_center import REVIEW_STATES, SOURCES
from .case_generation import generate
from .data import CASE_TYPES, SCOPES, normalize_case, version_id
from .service import RULE_STATES, RUN_MODES, RUN_STATES, paginate
from .store import ApiError, conflict, fields, invalid, missing
from . import trace_api


MAX_BODY_BYTES = 1024 * 1024
KEY_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
SUITE_PATH = re.compile(r"/suites/([^/]+)/versions/([^/]+)/cases(?:/([^/]+)/spec)?")
SUITE_PREVIEW_PATH = re.compile(r"/suites/([^/]+)/versions/([^/]+)/preview")
RUN_PATH = re.compile(r"/runs/([^/]+)(?:/(report|records|rescore|cancel|cases/([^/]+)))?")
EXPLANATION_PATH = re.compile(r"/runs/([^/]+)/cases/([^/]+)/explanation")
CATALOG_SUITE_PATH = re.compile(r"/suites/([^/]+)(?:/(cases|versions))?")
CATALOG_CASE_PATH = re.compile(r"/cases/([^/]+)")
AGENT_PATH = re.compile(r"/agents/([^/]+)(?:/(versions)(?:/([^/]+))?)?")
RULE_PATH = re.compile(r"/rule-versions/([^/]+)(/activate)?")
CENTER_SUITE = re.compile(r"/suites/([^/]+)/versions(?:/([^/]+)(?:/(publish|members|export|diff))?)?")
CENTER_CANDIDATE = re.compile(r"/candidates/([a-f0-9]{32})")


class RequestHeaders(Protocol):
    def get(self, name, default=None): ...

    def getlist(self, name): ...


@dataclass(frozen=True)
class ApiRequest:
    command: str
    headers: RequestHeaders
    body: bytes = b""
    collector_agents: frozenset[str] = frozenset()


def parameters(query, allowed=()):
    if set(query) - set(allowed) or any(len(value) != 1 for value in query.values()):
        raise invalid("查询参数未知或重复。")
    return {key: value[0] for key, value in query.items()}


def page(query):
    try:
        offset, limit = int(query.pop("offset", "0")), int(query.pop("limit", "20"))
    except ValueError as exc:
        raise invalid("分页参数必须为整数。") from exc
    if offset < 0 or not 1 <= limit <= 100:
        raise invalid("offset 不得为负，limit 必须在 1 到 100 之间。")
    return offset, limit


def choice(query, key, values, required=False):
    value = query.get(key)
    if (required or value is not None) and value not in values:
        raise invalid(f"{key} 必须为 {', '.join(values)}。")
    return value


def repeat_index(query):
    try:
        return int(query["repeat_index"]) if "repeat_index" in query else None
    except ValueError as exc:
        raise invalid("repeat_index 须为整数。") from exc


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def read_body(handler):
    media_type = handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "请使用 application/json。")
    if not handler.body:
        raise ApiError(400, "INVALID_JSON", "请求体不能为空。")
    try:
        return json.loads(handler.body.decode("utf-8"), parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ApiError(400, "INVALID_JSON", "请求不是有效的 UTF-8 JSON。") from exc


def request_key(handler):
    keys = handler.headers.getlist("Idempotency-Key")
    if len(keys) != 1 or not KEY_PATTERN.fullmatch(keys[0]):
        raise invalid("写请求需要一个有效的 Idempotency-Key。")
    return keys[0]


def center_read(center, path, query):
    if path == "/suites":
        args = parameters(query, ("scenario", "evaluation_scope", "case_type", "tag", "lifecycle", "offset", "limit"))
        choice(args, "evaluation_scope", SCOPES)
        choice(args, "case_type", CASE_TYPES)
        choice(args, "lifecycle", ("legacy", "draft", "published"))
        pagination = page(args)
        return paginate(center.list_suites(args), *pagination)
    if path == "/candidates":
        args = parameters(query, ("status", "source", "offset", "limit"))
        choice(args, "status", REVIEW_STATES)
        choice(args, "source", SOURCES)
        pagination = page(args)
        return paginate(center.list_candidates(args), *pagination)
    if match := CENTER_CANDIDATE.fullmatch(path):
        parameters(query)
        return center.candidate_detail(match[1])
    if match := CATALOG_CASE_PATH.fullmatch(path):
        args = parameters(query, ("version",))
        return normalize_case(center.catalog.case(match[1], args.get("version"))["definition"])
    if match := CENTER_SUITE.fullmatch(path):
        identity, version, operation = match.groups()
        if operation == "diff":
            return center.suite_diff(identity, parameters(query, ("base_version",)).get("base_version"), version)
        parameters(query)
        if operation == "members":
            return center.suite_members(identity, version)
        if operation == "export":
            return center.suite_export(identity, version)
        if version and operation is None:
            center.suite(identity, version)
            return center.catalog.suite_detail(identity, version, center.backend.run_statuses())
    raise missing("接口")


def center_write(backend, path, handler, query):
    parameters(query)
    if handler.command not in ("POST", "PUT"):
        raise missing("接口")
    payload = read_body(handler)
    if path == "/cases/generate" and handler.command == "POST":
        with backend.lock:
            backend.ensure_open()
        return generate(payload)
    center = backend.case_center
    with backend.lock:
        backend.ensure_open()
        if handler.command == "PUT":
            if match := CENTER_CANDIDATE.fullmatch(path):
                return center.review(match[1], payload)
            if (match := CENTER_SUITE.fullmatch(path)) and match[3] == "members":
                return center.change_members(match[1], match[2], payload)
            if (match := CENTER_SUITE.fullmatch(path)) and match[2] and match[3] is None:
                if not isinstance(payload, dict):
                    raise invalid("评测集须为对象。")
                if center.suite(match[1], match[2]).get("lifecycle") != "draft":
                    raise conflict("SUITE_NOT_DRAFT", "请派生草稿后再编辑。")
                return center.catalog.change_suite(match[1], {**payload, "version": match[2]},
                                                   backend.run_statuses(), managed=True)
        else:
            if path in ("/suites", "/suites/validate"):
                return center.create_suite(payload, validate=path.endswith("/validate"))
            if path in ("/cases/import", "/cases/validate"):
                return center.case_batch(payload, validate=path.endswith("/validate"))
            if path == "/candidates":
                return center.add_candidate(payload)
            if path == "/runs":
                return backend.start(payload, request_key(handler), published_only=True)
            if match := CENTER_SUITE.fullmatch(path):
                if match[3] == "publish":
                    return center.publish(match[1], match[2], payload)
                if match[2] is None:
                    return center.catalog.change_suite(match[1], payload, backend.run_statuses(), new_version=True,
                                                       managed=True)
    raise missing("接口")


def read_route(backend, path, query):
    if path == "/agents":
        return paginate(backend.agents.list(), *page(parameters(query, ("offset", "limit"))))
    if match := AGENT_PATH.fullmatch(path):
        identity, resource, version = match.groups()
        parameters(query)
        if version is not None:
            return backend.agents.config(identity, version)
        if resource is None:
            return backend.agents.detail(identity)
        raise missing("接口")
    if path == "/suites":
        args = parameters(query, ("workflow", "offset", "limit"))
        return backend.list_suites(choice(args, "workflow", backend.workflows), *page(args))
    if match := SUITE_PREVIEW_PATH.fullmatch(path):
        parameters(query)
        return backend.suite_preview(match[1], match[2])
    if match := SUITE_PATH.fullmatch(path):
        suite_id, version, case_id = match.groups()
        if case_id is not None:
            parameters(query)
            return backend.case_spec(suite_id, version, case_id)
        return backend.list_cases(suite_id, version, *page(parameters(query, ("offset", "limit"))))

    if match := CATALOG_SUITE_PATH.fullmatch(path):
        identity, resource = match.groups()
        if resource == "cases":
            args = parameters(query, ("version", "offset", "limit"))
            version = args.pop("version", None)
            if version is not None and not version_id(version):
                raise invalid("测试集版本无效。")
            return backend.list_cases(identity, version, *page(args), detailed=True)
        if resource is None:
            args = parameters(query, ("version",))
            return backend.catalog.suite_detail(identity, args.get("version"), backend.run_statuses())
    if path == "/cases":
        args = parameters(query, ("offset", "limit"))
        return paginate(backend.catalog.list_cases(backend.run_statuses()), *page(args))
    if match := CATALOG_CASE_PATH.fullmatch(path):
        args = parameters(query, ("version",))
        return backend.catalog.case_detail(match[1], args.get("version"), backend.run_statuses())

    if path == "/runs":
        args = parameters(query, ("suite_id", "suite_version", "workflow", "mode", "status", "offset", "limit"))
        choice(args, "mode", RUN_MODES)
        choice(args, "status", RUN_STATES)
        pagination = page(args)
        return backend.list_runs(args, *pagination)
    if match := EXPLANATION_PATH.fullmatch(path):
        args = parameters(query, ("repeat_index",))
        return backend.case_explanation(match[1], match[2], repeat_index(args))
    if match := RUN_PATH.fullmatch(path):
        run_id, resource, case_id = match.groups()
        if resource == "report":
            args = parameters(query, ("format",))
            return backend.report(run_id, choice(args, "format", ("json", "html")) or "json")
        if case_id is not None:
            args = parameters(query, ("repeat_index",))
            return backend.case_result(run_id, case_id, repeat_index(args))
        parameters(query)
        if resource == "records":
            return backend.records(run_id)
        if resource is None:
            return backend.run_status(run_id)

    if path == "/rule-versions":
        args = parameters(query, ("workflow", "status", "offset", "limit"))
        return backend.list_rules(choice(args, "workflow", backend.workflows, required=True),
                                  choice(args, "status", RULE_STATES), *page(args))
    if (match := RULE_PATH.fullmatch(path)) and match[2] is None:
        args = parameters(query, ("workflow",) if match[1] == "active" else ())
        return backend.rule_version(match[1], choice(args, "workflow", backend.workflows, required=match[1] == "active"))
    if path == "/comparisons":
        args = parameters(query, ("baseline_run_id", "candidate_run_id"))
        if not all(args.get(key) for key in ("baseline_run_id", "candidate_run_id")):
            raise invalid("需要 baseline_run_id 和 candidate_run_id。")
        return backend.comparison(args["baseline_run_id"], args["candidate_run_id"])
    raise missing("接口")


def write_route(backend, path, handler, query):
    if handler.command == "DELETE":
        args = parameters(query, ("version",))
        if (match := CATALOG_SUITE_PATH.fullmatch(path)) and match[2] is None:
            return backend.delete_suite(match[1], args.get("version"))
        raise missing("接口")
    parameters(query)
    if handler.command == "PUT":
        if (match := CATALOG_SUITE_PATH.fullmatch(path)) and match[2] is None:
            return backend.change_suite(match[1], read_body(handler))
        if match := CATALOG_CASE_PATH.fullmatch(path):
            return backend.save_case(read_body(handler), match[1])
        raise missing("接口")
    if path == "/agents":
        return backend.save_agent(read_body(handler), request_key(handler))
    if (match := AGENT_PATH.fullmatch(path)) and match[2] == "versions" and match[3] is None:
        return backend.save_agent(read_body(handler), request_key(handler), match[1])
    if path == "/suites":
        return backend.register_suite(read_body(handler))
    if path == "/suites/validate":
        return backend.validate_suite(read_body(handler))
    if (match := CATALOG_SUITE_PATH.fullmatch(path)) and match[2] == "versions":
        return backend.change_suite(match[1], read_body(handler), new_version=True)
    if path == "/cases":
        return backend.save_case(read_body(handler))
    if path == "/runs":
        return backend.start(read_body(handler), request_key(handler))
    if handler.command == "POST" and (match := RUN_PATH.fullmatch(path)) and match[2] == "cancel":
        payload = read_body(handler)
        fields(payload, (), ("allow_running",))
        allow_running = payload.get("allow_running", False)
        if not isinstance(allow_running, bool):
            raise invalid("allow_running 须为布尔值。")
        return backend.cancel_run(match[1], allow_running=allow_running)
    if (match := RUN_PATH.fullmatch(path)) and match[2] == "rescore":
        return backend.rescore(match[1], read_body(handler), request_key(handler))
    if path == "/rule-versions":
        return backend.create_candidate(read_body(handler), request_key(handler))
    if (match := RULE_PATH.fullmatch(path)) and match[2] is not None:
        return backend.activate(match[1], read_body(handler), request_key(handler))
    raise missing("接口")


def dispatch(backend, online, resource, raw_query, handler):
    try:
        query = parse_qs(raw_query, keep_blank_values=True, max_num_fields=20)
    except ValueError as exc:
        raise invalid("请求参数无法解析。") from exc
    center_prefix = "/case-center/"
    center_path = resource[len(center_prefix) - 1:] if resource.startswith(center_prefix) else None
    if iteration_api.handles(resource):
        return iteration_api.route(backend, resource, query, handler)
    if evaluator_api.handles(resource):
        return evaluator_api.route(backend, resource, query, handler, online=online)
    if attribution_api.handles(resource):
        return attribution_api.route(backend, resource, query, handler, online=online)
    if trace_api.handles(resource):
        return trace_api.route(backend, resource, query, handler)
    if online_api.matches(resource):
        return online_api.route(online, resource, handler, query)
    if handler.command == "GET":
        with backend.lock:
            backend.ensure_catalog_ready()
            return 200, (center_read(backend.case_center, center_path, query) if center_path
                         else read_route(backend, resource, query))
    with backend.lock:
        backend.ensure_catalog_ready()
    return (center_write(backend, center_path, handler, query) if center_path
            else write_route(backend, resource, handler, query))
