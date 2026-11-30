
"""HTTP endpoints mounted on the existing localhost workbench."""

import json
import logging
import re
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .data import WORKFLOWS
from .mock_article import make_submission
from .service import MODES, RULE_STATES, RUN_STATES, fields
from .store import ApiError, invalid, missing


LOGGER = logging.getLogger(__name__)
MAX_BODY_BYTES = 1024 * 1024
KEY_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
SUITE_PATH = re.compile(r"/suites/([^/]+)/versions/([^/]+)/cases(?:/([^/]+)/spec)?")
RUN_PATH = re.compile(r"/runs/([^/]+)(?:/(report|cases/([^/]+)))?")
RULE_PATH = re.compile(r"/rule-versions/([^/]+)(/activate)?")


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


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def read_body(handler):
    media_type = handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "请使用 application/json。")
    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError as exc:
        raise ApiError(400, "INVALID_LENGTH", "请求长度无效。") from exc
    if length > MAX_BODY_BYTES:
        raise ApiError(413, "BODY_TOO_LARGE", "请求体超过 1 MiB。")
    if length < 1:
        raise ApiError(400, "INVALID_JSON", "请求体不能为空。")
    try:
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise ValueError("incomplete body")
        return json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ApiError(400, "INVALID_JSON", "请求不是有效的 UTF-8 JSON。") from exc


def request_key(handler):
    keys = handler.headers.get_all("Idempotency-Key", [])
    if len(keys) != 1 or not KEY_PATTERN.fullmatch(keys[0]):
        raise invalid("写请求需要一个有效的 Idempotency-Key。")
    return keys[0]


def read_route(backend, path, query):
    if path == "/suites":
        args = parameters(query, ("workflow", "offset", "limit"))
        return backend.list_suites(choice(args, "workflow", WORKFLOWS), *page(args))
    if match := SUITE_PATH.fullmatch(path):
        suite_id, version, case_id = match.groups()
        if case_id is not None:
            parameters(query)
            return backend.case_spec(suite_id, version, case_id)
        return backend.list_cases(suite_id, version, *page(parameters(query, ("offset", "limit"))))

    if path == "/runs":
        args = parameters(query, ("suite_id", "workflow", "mode", "status", "offset", "limit"))
        choice(args, "workflow", WORKFLOWS)
        choice(args, "mode", MODES)
        choice(args, "status", RUN_STATES)
        pagination = page(args)
        return backend.list_runs(args, *pagination)
    if match := RUN_PATH.fullmatch(path):
        run_id, resource, case_id = match.groups()
        if resource == "report":
            args = parameters(query, ("format",))
            return backend.report(run_id, choice(args, "format", ("json", "html")) or "json")
        parameters(query)
        if case_id is not None:
            return backend.case_result(run_id, case_id)
        return backend.run_status(run_id)

    if path == "/rule-versions":
        args = parameters(query, ("workflow", "status", "offset", "limit"))
        return backend.list_rules(choice(args, "workflow", WORKFLOWS, required=True),
                                  choice(args, "status", RULE_STATES), *page(args))
    if (match := RULE_PATH.fullmatch(path)) and match[2] is None:
        args = parameters(query, ("workflow",) if match[1] == "active" else ())
        return backend.rule_version(match[1], choice(args, "workflow", WORKFLOWS, required=match[1] == "active"))
    if path == "/comparisons":
        args = parameters(query, ("baseline_run_id", "candidate_run_id"))
        if not all(args.get(key) for key in ("baseline_run_id", "candidate_run_id")):
            raise invalid("需要 baseline_run_id 和 candidate_run_id。")
        return backend.comparison(args["baseline_run_id"], args["candidate_run_id"])
    raise missing("接口")


def write_route(backend, path, handler):
    if path == "/runs":
        return backend.start(read_body(handler), request_key(handler))
    if path == "/mock/article-records":
        # Prepare records for review or submission. This route does not persist a run.
        payload = read_body(handler)
        fields(payload, ("suite_id", "suite_version", "rule_version_id"))
        with backend.lock:
            suite = backend.suite(payload["suite_id"], payload["suite_version"])
            if suite["suite_id"] != "article-smoke":
                raise invalid("内置 Mock 只支持图文演示套题。")
            version = backend.rule_version(payload["rule_version_id"], "article")
            if version["id"] != payload["rule_version_id"]:
                raise invalid("请先读取并固定规则版本。")
            cases = backend.list_cases(suite["suite_id"], suite["suite_version"], 0, 100)["items"]
        return 200, make_submission(suite["suite_id"], suite["suite_version"], cases, version)
    if path == "/rule-versions":
        return backend.create_candidate(read_body(handler), request_key(handler))
    if (match := RULE_PATH.fullmatch(path)) and match[2] is not None:
        return backend.activate(match[1], read_body(handler), request_key(handler))
    raise missing("接口")


def dispatch(handler, path):
    backend = handler.server.project_b
    resource = path[len("/api/v1"):]
    try:
        if backend is None:
            raise missing("接口")
        query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True, max_num_fields=20)
        if handler.command == "GET":
            with backend.lock:
                payload = read_route(backend, resource, query)
            status = 200
        else:
            parameters(query)
            status, payload = write_route(backend, resource, handler)
    except ApiError as exc:
        status, payload = exc.status, exc.body
    except ValueError:
        error = invalid("请求参数无法解析。")
        status, payload = error.status, error.body
    except Exception:
        error_id = uuid4().hex
        LOGGER.error("Project B request failed: %s", error_id)
        status, payload = 500, {"error": {"code": "INTERNAL_ERROR", "message": "服务未能完成请求。",
                                          "details": {"error_id": error_id}}}
    if isinstance(payload, bytes):
        handler._send(status, payload, "text/html; charset=utf-8")
    else:
        handler._send(status, payload)
