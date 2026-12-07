"""Versioned HTTP routes for the online evaluation and monitoring workspace."""

import re

from .online_import import import_execution
from .online_metrics import DIMENSIONS
from .service import paginate
from .store import missing

MONITOR = ("overview", "metrics", "agents", "models", "skills", "tools", "dashboard")
CONFIGURATION = {"/sampling-policies": "policy", "/monitoring/rules": "rule", "/patrol-plans": "patrol"}
RESOURCE = re.compile(r"(/online-evaluations|/monitoring/alerts|/monitoring/rules|/sampling-policies|/patrol-plans)"
                      r"/([a-f0-9]{32})(?:/([a-z-]+))?")
PREFIXES = ("/monitoring/", "/online-evaluations", "/sampling-policies", "/patrol-plans", "/online-executions/")
WINDOW = ("start", "end", "grain", *DIMENSIONS)
QUALITY = ("start", "end", "agent_id", "agent_version", "environment_id", "task_type", "policy_id", "status", "source")


def matches(path):
    return path.startswith(PREFIXES)


def route(center, path, handler, query):
    from .api import page, parameters, read_body, request_key

    match = RESOURCE.fullmatch(path)
    method = handler.command
    if method == "GET":
        if path.startswith("/monitoring/") and (tab := path.removeprefix("/monitoring/")) in MONITOR:
            data = center.monitor(parameters(query, WINDOW))
            if tab == "dashboard":
                return 200, data
            if tab == "overview":
                return 200, data["overview"]
            if tab == "metrics":
                return 200, {"items": data["series"], "anomalies": data["anomalies"]}
            return 200, {"items": data[tab]}
        if path == "/online-evaluations/summary":
            return 200, center.summaries(parameters(query, QUALITY))
        if path == "/online-evaluations":
            params = parameters(query, (*QUALITY, "offset", "limit"))
            offset, limit = page(params)
            rows, total = center.evaluations(params, offset=offset, limit=limit)
            return 200, {"items": rows, "total": total, "offset": offset, "limit": limit}
        if path in CONFIGURATION:
            paging = page(parameters(query, ("offset", "limit")))
            kind = CONFIGURATION[path]
            return 200, paginate(center.patrols() if kind == "patrol" else center.configurations(kind), *paging)
        if path == "/monitoring/alerts":
            params = parameters(query, ("start", "end", "agent_id", "agent_version", "status", "offset", "limit"))
            paging = page(params)
            start, end, filters = center.window(params)
            if "status" in params:
                filters["status"] = params["status"]
            return 200, paginate(center.alerts(start=start, end=end, filters=filters), *paging)
        if match:
            collection, identity, action = match.groups()
            if collection == "/patrol-plans" and action == "executions":
                return 200, paginate(center.patrol_history(identity), *page(parameters(query, ("offset", "limit"))))
            parameters(query)
            if collection == "/monitoring/alerts" and not action:
                return 200, center.alert(identity)
            if collection == "/online-evaluations" and not action:
                return 200, center.evaluation(identity)
    else:
        parameters(query)
        if method == "POST" and path in {"/online-executions/import", "/online-executions/import/validate"}:
            return import_execution(center, read_body(handler), preview=path.endswith("/validate"))
        if method == "POST" and path in CONFIGURATION:
            return center.configure(CONFIGURATION[path], None, read_body(handler), request_key(handler))
        if match:
            collection, identity, action = match.groups()
            if method == "PATCH" and collection in CONFIGURATION and not action:
                return center.configure(CONFIGURATION[collection], identity, read_body(handler), request_key(handler))
            if method == "POST":
                if collection == "/monitoring/alerts" and action in {"acknowledge", "close"}:
                    return center.update_alert(identity, action, request_key(handler), read_body(handler))
                if collection == "/monitoring/alerts" and action == "case-candidate":
                    return center.alert_candidate(identity, request_key(handler), read_body(handler))
                if collection == "/online-evaluations" and action in {"rescore", "review", "cancel"}:
                    return center.change_evaluation(identity, action, request_key(handler), read_body(handler))
                if collection == "/online-evaluations" and action == "case-candidate":
                    return center.candidate(identity, request_key(handler), read_body(handler))
                if collection == "/patrol-plans" and action == "run":
                    return center.trigger_patrol(identity, request_key(handler), read_body(handler))
    raise missing("在线中心接口")
