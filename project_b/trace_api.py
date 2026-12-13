"""HTTP routes for the Collector and the localhost Trace workbench."""

from datetime import datetime, timezone
import re

from sdk.python.src.project_b_agent_sdk.schema import validate_id, validate_trace

from .records import normalize_trace
from .store import ApiError, conflict, invalid, missing
from .trace_protocol import decode, digest, leaks_identity, read_upload
from .trace_store import FILTERS

DETAIL = re.compile(r"/traces/([^/]+)/([^/]+)(?:/(raw|export|spans)(?:/([^/]+))?)?")
TRIAL = re.compile(r"/runs/([a-f0-9]{32})/trials/([a-f0-9]{32})/traces(?:/(snapshot))?")
IMPORT_LIMIT = 8 * 1024 * 1024
EXPORT_FORMAT = "project-b-trace-export-v1"
STATUSES = {"missing", "collecting", "partial", "complete", "empty"}


def handles(path):
    return path == "/traces" or path.startswith("/traces/") or TRIAL.fullmatch(path) is not None


def arguments(query, allowed=()):
    if set(query) - set(allowed) or any(len(items) != 1 for items in query.values()):
        raise invalid("Trace 查询参数未知或重复。")
    values = {key: items[0] for key, items in query.items()}
    if any(not value or len(value) > 256 for value in values.values()):
        raise invalid("Trace 查询参数为空或超过长度限制。")
    return values


def page(args, maximum=100):
    try:
        offset, limit = int(args.pop("offset", "0")), int(args.pop("limit", "20"))
    except ValueError as exc:
        raise invalid("分页参数必须为整数。") from exc
    if not 0 <= offset <= 1_000_000 or not 1 <= limit <= maximum:
        raise invalid(f"分页超出范围。limit 须为 1 至 {maximum}。")
    return offset, limit


def filter_args(query, allowed):
    args = arguments(query, FILTERS | set(allowed))
    for field, choices in {
        "source": {"sdk", "http", "import"}, "collection_status": STATUSES,
        "execution_status": {"ok", "error", "cancelled", "completed", "failed"}, "sort": {"time", "duration"},
    }.items():
        if field in args and args[field] not in choices:
            raise invalid(f"{field} 参数无效。")
    for field in ("start", "end"):
        if field in args:
            try:
                value = datetime.fromisoformat(args[field].replace("Z", "+00:00"))
                if value.tzinfo is None:
                    raise ValueError("missing offset")
                args[field] = value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            except (ValueError, OverflowError) as exc:
                raise invalid("时间筛选需使用带时区的 ISO 8601 时间。") from exc
    if args.get("start", "") > args.get("end", "\uffff"):
        raise invalid("开始时间必须早于结束时间。")
    return args


def identifier(value):
    try:
        validate_id(value)
    except ValueError as exc:
        raise invalid("Trace 标识格式无效。") from exc
    return value


def read_identifier(value):
    return identifier({"!dot": ".", "!dotdot": ".."}.get(value, value))


def import_plan(payload, fallback_agent="imported"):
    if (not isinstance(payload, dict) or len({"document", "document_json"} & payload.keys()) != 1
            or set(payload) - {"document", "document_json", "agent_id", "run_id", "trial_id"}):
        raise invalid("导入需要 document，可选 agent_id。")
    document = payload.get("document")
    if "document_json" in payload:
        if not isinstance(payload["document_json"], str):
            raise invalid("document_json 须为 JSON 文本。")
        try:
            document = decode(payload["document_json"].lstrip("\ufeff").encode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise invalid("文件不是有效的 JSON。") from exc
    bundled_events = None
    agent = identifier(payload.get("agent_id", fallback_agent))
    if isinstance(document, dict) and document.get("format") == EXPORT_FORMAT:
        content = document.get("evidence")
        if not isinstance(content, list) or any(not isinstance(item, dict) for item in content):
            raise invalid("导出文件 evidence 字段无效。")
        envelopes = [item["content"] for item in content if isinstance(item.get("content"), dict)
                     and item["content"].get("schema_version") == "1"]
        legacy = [item["content"]["events"] for item in content if isinstance(item.get("content"), dict)
                  and "events" in item["content"]]
        if envelopes:
            document = {"traces": envelopes}
            bundled_events = legacy[0] if legacy else None
        elif legacy:
            document = legacy[0]
        else:
            raise invalid("导出文件没有可导入的证据。")
    if isinstance(document, list) or isinstance(document, dict) and "trace" in document and "spans" not in document:
        events = document if isinstance(document, list) else document["trace"]
        if isinstance(document, dict) and isinstance(document.get("observation"), dict) and document["observation"].get("trace") is False:
            raise invalid("该 ExecutionRecord 未观测到 Trace。")
        try:
            events = normalize_trace(events)
        except (ApiError, TypeError) as exc:
            if isinstance(events, list):
                previous, seen = -1, set()
                for index, event in enumerate(events):
                    try:
                        normalize_trace([event])
                        if event["seq"] <= previous or event["id"] in seen:
                            raise ValueError("ordered unique events required")
                        previous = event["seq"]
                        seen.add(event["id"])
                    except (ApiError, ValueError, TypeError) as item_error:
                        raise ApiError(422, "INVALID_REQUEST", "历史事件格式无效。",
                                       {"path": f"trace[{index}]"}) from item_error
            raise invalid("历史事件数组超限或格式无效。") from exc
        declared = {field: document[field] for field in ("run_id", "trial_id", "case_id", "agent_id", "agent_version")
                    if isinstance(document, dict) and field in document}
        return "execution_record" if isinstance(document, dict) else "legacy_events", [
            {"key": (agent, "import-" + digest({"events": events, "declared": declared})[:40]),
             "events": events, "declared": declared}
        ]
    if isinstance(document, dict) and "traces" in document:
        if set(document) != {"traces"}:
            raise invalid("Trace v1 批次仅接受 traces。")
        envelopes = document["traces"]
    else:
        envelopes = [document]
    if not isinstance(envelopes, list) or not 1 <= len(envelopes) <= 4096:
        raise invalid("导入文件缺少 Trace v1 信封或信封数量超限。")
    groups = {}
    for index, envelope in enumerate(envelopes):
        try:
            validate_trace(envelope)
        except (ValueError, OverflowError, RecursionError) as exc:
            path = f"traces[{index}]"
            raise ApiError(422, "INVALID_REQUEST", "Trace v1 信封或 Span 无效。", {"path": path}) from exc
        key = envelope["agent_id"], envelope["trace_id"]
        groups.setdefault(key, []).append(envelope)
    result = []
    for original, items in groups.items():
        declared = items[0]
        identity = (agent, "import-" + digest(original)[:40])
        rewritten = [{**item, "agent_id": agent, "trace_id": identity[1], "run_id": None, "trial_id": None}
                     for item in items]
        names = ("agent_id", "agent_version", "trace_id", "run_id", "trial_id")
        association = {field: declared.get(field) for field in names}
        if any(any(item.get(field) != association[field] for field in names) for item in items):
            raise invalid("同一导入 Trace 的自声明关联发生变化。")
        group = {"key": identity, "items": rewritten, "original": items, "declared": association}
        if bundled_events is not None:
            group["events"] = normalize_trace(bundled_events)
        result.append(group)
    return "trace_v1", result


def accept_import(backend, args, preview):
    fmt, groups = import_plan(args)
    secrets = tuple(backend.trace_access.secrets.values())
    structural_ids = [value for group in groups for value in group["key"]]
    for group in groups:
        for item in group.get("items", []):
            for span in item["spans"]:
                structural_ids.extend((span["span_id"], span["parent_span_id"]))
    if any(leaks_identity(value, secrets) for value in structural_ids):
        raise invalid("导入标识包含凭据。")
    run, trial = args.get("run_id"), args.get("trial_id")
    if (run is None) != (trial is None):
        raise invalid("关联 Run 与 Trial 须同时指定。")
    association = (identifier(run), identifier(trial)) if run is not None else None
    result = backend.traces.import_traces(groups, secrets, preview, association)
    return (200 if preview or all(item["duplicate"] for item in result) else 201), {"format": fmt, "items": result}


def route(backend, path, query, handler):
    store = backend.traces
    method = handler.command
    if method == "POST" and path == "/traces":
        arguments(query)
        batch = read_upload(handler.body)
        with backend.lock:
            backend.trace_access.authorize(batch, handler.collector_agents, backend.agents)
        return 200, store.ingest(batch, tuple(backend.trace_access.secrets.values()))
    if method == "POST" and path in {"/traces/import", "/traces/import/validate"}:
        arguments(query)
        return accept_import(backend, read_upload(handler.body), path.endswith("/validate"))
    if match := TRIAL.fullmatch(path):
        arguments(query)
        run, trial, snapshot = match.groups()
        if method == "GET" and not snapshot:
            return 200, {"items": store.trial_traces(run, trial)}
        if method == "POST" and snapshot:
            if backend.run_status(run)["status"] != "completed":
                raise invalid("评测完成后才能创建供重评分使用的快照。")
            captured = store.snapshot(run, trial)
            return 201, {"snapshot_id": captured["snapshot_id"], "trial_id": trial}
    if method != "GET":
        raise missing("接口")
    if path == "/traces":
        args = filter_args(query, ("offset", "limit", "sort"))
        offset, limit = page(args)
        sort = args.pop("sort", "time")
        return 200, store.query(args, offset, limit, sort)
    if path == "/traces/summary":
        return 200, store.summary(filter_args(query, ()))
    if match := DETAIL.fullmatch(path):
        agent, trace, section, span = match.groups()
        key = read_identifier(agent), read_identifier(trace)
        if span and section != "spans":
            raise missing("接口")
        if section == "raw":
            return 200, store.raw(key, *page(arguments(query, ("offset", "limit")), maximum=32))
        options = arguments(query, ("snapshot_id", "span_source") if span else ("snapshot_id",))
        snapshot_id = options.get("snapshot_id")
        if snapshot_id:
            identifier(snapshot_id)
        if section == "export":
            detail, evidence = store.export(key, snapshot_id)
            spans = detail.pop("spans")
            return 200, {"format": EXPORT_FORMAT, "trace": detail, "spans": spans, "evidence": evidence}
        detail = store.read(key, snapshot_id)
        spans = detail.pop("spans")
        if section == "spans":
            if span:
                span = read_identifier(span)
                source = options.get("span_source")
                if source is not None and source not in {"sdk", "http", "import", "import-legacy"}:
                    raise invalid("span_source 参数无效。")
                matches = [item for item in spans if item["span_id"] == span
                           and (source is None or item["source"] == source)]
                if len(matches) > 1:
                    raise conflict("AMBIGUOUS_SPAN", "此 Span ID 有多个来源，请指定 span_source。")
                if not matches:
                    raise missing("Span")
                return 200, matches[0]
            tree = [{k: v for k, v in item.items() if k not in {"input", "output", "error", "event", "metadata"}}
                    for item in spans]
            return 200, {"items": tree}
        return 200, detail
    raise missing("接口")
