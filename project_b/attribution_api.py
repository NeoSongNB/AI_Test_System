"""API dispatcher for the independent attribution center."""
import re

from .attribution import AttributionCenter
from .store import missing

RESOURCE = re.compile(r"/attributions/([a-f0-9]{64})(?:/(review|case-candidate))?")
RUN = re.compile(r"/attributions/runs/([a-f0-9]{32})")
ONLINE = re.compile(r"/attributions/online-evaluations/([a-f0-9]{32})")


def handles(path):
    return path == "/attributions" or path.startswith("/attributions/")


def route(backend, path, query, handler, *, online=None):
    from .api import parameters, page, read_body, choice
    from .service import paginate

    method = handler.command
    with backend.lock:
        backend.ensure_catalog_ready()
        center = AttributionCenter(backend, online)
        if method == "GET":
            if path == "/attributions":
                args = parameters(query, ("run_id", "evaluation_id", "status", "offset", "limit"))
                choice(args, "status", ("draft", "confirmed", "insufficient"))
                offset, limit = page(args)
                return 200, paginate(center.list(args.get("run_id"), args.get("status"),
                                                  args.get("evaluation_id")), offset, limit)
            parameters(query)
            match = RUN.fullmatch(path)
            if match:
                return 200, center.run(match[1])
            if match := ONLINE.fullmatch(path):
                return 200, center.online_failures(match[1])
            item = RESOURCE.fullmatch(path)
            if item and item[2] is None:
                return 200, center.detail(item[1])
        if method == "POST":
            parameters(query)
            backend.ensure_open()
            if path == "/attributions":
                return center.create(read_body(handler))
            item = RESOURCE.fullmatch(path)
            if item and item[2] == "review":
                return 200, center.review(item[1], read_body(handler))
            if item and item[2] == "case-candidate":
                return center.candidate(item[1], read_body(handler))
    raise missing("归因接口")
