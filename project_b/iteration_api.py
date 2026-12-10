"""HTTP entry point for the self-contained iteration center."""

import re

from .iteration_center import IterationCenter, KINDS, STATES
from .store import missing

RESOURCE = re.compile(r"/iterations/([a-f0-9]{32})(?:/(candidate-rescore|compare|review|release))?")


def handles(path):
    return path == "/iterations" or path.startswith("/iterations/")


def route(backend, resource, query, handler):
    from .api import choice, page, parameters, read_body, request_key

    center = IterationCenter(backend)
    match = RESOURCE.fullmatch(resource)
    if handler.command == "GET":
        if resource == "/iterations":
            filters = parameters(query, ("kind", "status", "offset", "limit"))
            choice(filters, "kind", KINDS)
            choice(filters, "status", STATES)
            offset, limit = page(filters)
            return 200, center.list(filters, offset, limit)
        parameters(query)
        if match and not match[2]:
            return 200, center.get(match[1])
    elif handler.command == "POST":
        parameters(query)
        if resource == "/iterations":
            return center.create(read_body(handler), request_key(handler))
        if match and match[2] == "candidate-rescore":
            return center.candidate_rescore(match[1], read_body(handler), request_key(handler))
        if match and match[2] == "compare":
            return center.compare(match[1], read_body(handler), request_key(handler))
        if match and match[2] == "review":
            return center.review(match[1], read_body(handler), request_key(handler))
        if match and match[2] == "release":
            return center.release(match[1], read_body(handler), request_key(handler))
    raise missing("迭代中心接口")
