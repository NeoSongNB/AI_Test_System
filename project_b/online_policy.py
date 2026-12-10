"""Validate online policies against the existing Agent and Case catalogs."""

from urllib.parse import urlsplit

from .checks import EVALUATOR_VERSION
from .online_metrics import DIMENSIONS, finite, label
from .service import fields, fingerprint
from .store import invalid

COMMON = ("name", "enabled")
MODES = ("random", "condition", "anomaly", "all")
STATES = ("ok", "error", "timeout", "cancelled")
RULE_METRICS = {"agent_failure_rate", "tool_failure_rate", "p95", "tokens", "cost",
                "trace_complete_rate", "exception_count", "required_pass_rate"}


def integer(value, minimum, maximum, field):
    if type(value) is not int or not minimum <= value <= maximum:
        raise invalid(f"{field} 须为 {minimum}–{maximum} 的整数。")
    return value


def bounded_number(value, minimum, maximum, field):
    if not finite(value) or not minimum <= value <= maximum:
        raise invalid(f"{field} 须为 {minimum}–{maximum} 的数字。")
    return value


def published_suite(backend, identity, version):
    suite = backend.suite(identity, version)
    if suite.get("lifecycle") not in {"published", "frozen"}:
        raise invalid("请使用 Case 中心已发布的评测集版本。")
    return suite


def evaluator(backend, payload):
    fields(payload, ("suite_id", "suite_version", "case_id"), ("evaluator_version_id",))
    suite = published_suite(backend, payload["suite_id"], payload["suite_version"])
    case = next((case for case in suite["cases"] if case["case_id"] == payload["case_id"] and case["enabled"]), None)
    if case is None:
        raise invalid("请选择已启用的 Case 版本。")
    checks = case["checks"]
    metadata = {}
    if payload.get("evaluator_version_id"):
        from .evaluator_center import EvaluatorCenter
        center = EvaluatorCenter(backend)
        selected = center.version(payload["evaluator_version_id"], published=True)
        rubric = center.matching(selected, case["case_id"])
        checks = [row["check"] for row in rubric]
        metadata = {"evaluator_version_id": selected["version_id"], "evaluator_snapshot_hash": selected["snapshot_hash"],
                    "categories": {row["check"]["check_id"]: row["category"] for row in rubric}}
    if not checks or any(not isinstance(check, dict) for check in checks):
        raise invalid("请选择包含声明式检查的已启用 Case 或 Evaluator 版本。")
    snapshot = {"case_id": case["case_id"], "case_version": case["case_version"], "checks": checks, **metadata}
    return {**payload, **snapshot, "version": EVALUATOR_VERSION + ":" + fingerprint(snapshot),
            "engine_version": EVALUATOR_VERSION}


def selector(value, extra=()):
    fields(value, (), (*DIMENSIONS, *extra))
    for key in DIMENSIONS:
        if key in value and not label(value[key]):
            raise invalid(f"{key} 须为非空文本。")
    return value


def sampling(backend, data):
    fields(data, ("name", "agent_id", "mode", "evaluator"),
           ("enabled", "ratio", "filters", "hourly_limit", "daily_limit", "timeout_ms",
            "judge_cost_limit", "auto_candidate", "lookback_hours"))
    if data["mode"] not in MODES or not label(data["agent_id"]):
        raise invalid("请选择 Agent 和有效的抽样方式。")
    backend.agents.detail(data["agent_id"])
    filters = selector(data.get("filters", {}), ("status", "exception", "min_ms", "max_ms", "min_tokens",
                                                  "max_tokens", "versions"))
    if "agent_id" in filters:
        raise invalid("策略的 Agent 请在 agent_id 中指定。")
    if ("status" in filters and filters["status"] not in STATES
            or "exception" in filters and not label(filters["exception"])):
        raise invalid("执行状态或异常类型无效。")
    if "versions" in filters and (not isinstance(filters["versions"], list) or not 1 <= len(filters["versions"]) <= 20
                                  or not all(label(item) for item in filters["versions"])):
        raise invalid("versions 须为 1–20 个明确的 Agent 版本。")
    for low, high in (("min_ms", "max_ms"), ("min_tokens", "max_tokens")):
        if any(key in filters and not finite(filters[key]) for key in (low, high)):
            raise invalid("耗时和 Token 的范围须为非负数字。")
        if filters.get(low, 0) > filters.get(high, 1e15):
            raise invalid("范围的最小值不得大于最大值。")
    ratio = bounded_number(data.get("ratio", .05 if data["mode"] == "random" else 1), .00001, 1, "ratio")
    if data["mode"] == "all" and ratio != 1:
        raise invalid("全量模式的抽样比例须为 1。")
    if data["mode"] == "random" and ratio == 1:
        raise invalid("如需全量评测，请显式选择全量模式。")
    if data.get("judge_cost_limit", 0) != 0:
        raise invalid("当前仅使用确定性评分，Judge 成本上限须为 0。")
    if type(data.get("auto_candidate", False)) is not bool:
        raise invalid("auto_candidate 须为布尔值。")
    return {**data, "evaluator": evaluator(backend, data["evaluator"]), "ratio": ratio, "filters": filters,
            "hourly_limit": integer(data.get("hourly_limit", 25), 1, 250, "hourly_limit"),
            "daily_limit": integer(data.get("daily_limit", 100), 1, 2000, "daily_limit"),
            "timeout_ms": integer(data.get("timeout_ms", 5000), 10, 60000, "timeout_ms"),
            "lookback_hours": integer(data.get("lookback_hours", 24), 1, 168, "lookback_hours"),
            "judge_cost_limit": 0, "auto_candidate": data.get("auto_candidate", False)}


def monitor_rule(_backend, data):
    fields(data, ("name", "metric", "threshold", "operator"), ("enabled", "filters", "window_minutes",
           "minimum_samples", "consecutive", "cooldown_minutes", "severity"))
    metric = data["metric"]
    if not isinstance(metric, str) or metric not in RULE_METRICS or data["operator"] not in ("lt", "gt", "lte", "gte"):
        raise invalid("监控指标或比较条件无效。")
    filters = selector(data.get("filters", {}), ("exception", "policy_id", "currency"))
    if metric == "tool_failure_rate" and "tool" not in filters:
        raise invalid("工具失败率规则须指定工具。")
    if metric == "exception_count" and not label(filters.get("exception")):
        raise invalid("异常计数规则须指定异常类型。")
    if metric == "required_pass_rate" and not label(filters.get("policy_id")):
        raise invalid("必过项通过率规则须指定一个抽样策略。")
    if metric == "cost" and not label(filters.get("currency")):
        raise invalid("成本规则须指定币种。")
    severity = data.get("severity", "warning")
    if severity not in ("info", "warning", "critical"):
        raise invalid("严重程度无效。")
    return {**data, "threshold": bounded_number(data["threshold"], 0, 1 if metric.endswith("_rate") else 1e15, "threshold"),
            "filters": filters, "severity": severity,
            "window_minutes": integer(data.get("window_minutes", 5), 1, 1440, "window_minutes"),
            "minimum_samples": integer(data.get("minimum_samples", 5), 1, 10000, "minimum_samples"),
            "consecutive": integer(data.get("consecutive", 1), 1, 30, "consecutive"),
            "cooldown_minutes": integer(data.get("cooldown_minutes", 15), 0, 1440, "cooldown_minutes")}


def patrol(backend, data):
    fields(data, ("name", "agent_id", "agent_version", "environment_id", "suite_id", "suite_version",
                  "authorized"), ("enabled", "interval_minutes", "threshold", "timeout_seconds"))
    config = backend.agents.config(data["agent_id"], data["agent_version"])
    suite = published_suite(backend, data["suite_id"], data["suite_version"])
    # The first release dispatches only to a confirmed local isolated Agent.
    host = urlsplit(config["base_url"]).hostname
    if (data["environment_id"] not in ("test", "sandbox") or data["authorized"] is not True
            or host not in {"localhost", "127.0.0.1", "::1"}):
        raise invalid("巡检须明确授权，且使用本机 test 或 sandbox 环境。")
    active = [case for case in suite["cases"] if case["enabled"]]
    if not active:
        raise invalid("巡检需要已启用的 Case。")
    bound = config["timeout"]["execution_timeout_ms"] * len(active)
    timeout = integer(data.get("timeout_seconds", 600), 1, 3600, "timeout_seconds")
    if bound > timeout * 1000:
        raise invalid("Agent 单题超时乘以用例数超过计划的运行时长。")
    frozen = [(case["case_id"], case["case_version"], case["expected"], case["checks"]) for case in active]
    return {**data, "timeout_seconds": timeout,
            "interval_minutes": integer(data.get("interval_minutes", 60), 1, 10080, "interval_minutes"),
            "threshold": bounded_number(data.get("threshold", 1), 0, 1, "threshold"),
            "evaluator_version": EVALUATOR_VERSION + ":" + fingerprint(frozen)}


VALIDATORS = {"policy": sampling, "rule": monitor_rule, "patrol": patrol}
