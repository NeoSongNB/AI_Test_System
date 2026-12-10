"""Evaluator-center resource dispatch mounted by project_b.api."""
import re

from .evaluator_center import EvaluatorCenter
from .store import fields, missing, invalid

PREFIX = "/evaluator-center/"
VERSION = re.compile(r"/versions/([a-f0-9]{32})(/publish)?")
SUMMARY = re.compile(r"/rescores/([a-f0-9]{32})")
CALIBRATION = re.compile(r"/calibration/results/([a-f0-9]{32})")


def handles(resource):
    return resource.startswith(PREFIX)


def route(backend, resource, query, handler):
    # Lazy import keeps this module usable without creating a cycle at dispatch.
    from .api import parameters, read_body, request_key
    path = resource[len(PREFIX) - 1:]
    center = EvaluatorCenter(backend)
    with backend.lock:
        backend.ensure_open()
        if handler.command == "GET":
            args = parameters(query, ("run_id",) if path == "/reviews" else ("status",) if path == "/versions" else ())
            if path == "/versions":
                status = args.get("status")
                if status not in (None, "draft", "published"):
                    raise invalid("status 必须为 draft 或 published。")
                return 200, {"items": [v for v in center.list_versions() if status is None or v["status"] == status]}
            if path == "/reviews":
                return 200, {"items": center.reviews(args.get("run_id"))}
            if path == "/calibration/samples":
                return 200, {"items": center.samples()}
            if path == "/rescores":
                return 200, {"items": center.rescore_runs()}
            if (match := VERSION.fullmatch(path)) and not match[2]:
                return 200, center.version(match[1])
            if match := SUMMARY.fullmatch(path):
                return 200, center.summary(match[1])
            if match := CALIBRATION.fullmatch(path):
                return 200, center.calibration_result(match[1])
        elif handler.command == "POST":
            parameters(query)
            payload = read_body(handler)
            if path == "/versions":
                return 201, center.create(payload)
            if (match := VERSION.fullmatch(path)) and match[2]:
                fields(payload, ())
                return 200, center.publish(match[1])
            if path == "/reviews":
                return 201, center.review(payload)
            if path == "/calibration/samples":
                return 201, center.calibration_sample(payload)
            if path == "/calibration/compare":
                return 200, center.calibrate(payload)
            if path == "/rescores":
                return 202, center.rescore(payload, request_key(handler))
    raise missing("接口")
