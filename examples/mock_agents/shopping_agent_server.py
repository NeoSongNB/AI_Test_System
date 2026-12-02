"""Independent, deterministic HTTP Agent for shopping and protocol verification."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import sleep

if __package__:
    from .shopping_source.run_eval import ShoppingWorld, run_agent
else:
    from shopping_source.run_eval import ShoppingWorld, run_agent


def shopping_worlds():
    data = Path(__file__).with_name("shopping_source") / "cases.json"
    return {case["input"]["request_id"]: case["world"] for case in json.loads(data.read_text(encoding="utf-8"))}


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, status, data, content_type="application/json"):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8") if content_type == "application/json" else data
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except OSError:
            pass

    def result(self, payload):
        inputs = payload.get("query")
        token = self.headers.get("Authorization") or self.headers.get("X-Test-Key")
        if isinstance(inputs, dict) and inputs.get("request_id") in self.server.worlds:
            world = ShoppingWorld(self.server.worlds[inputs["request_id"]], inputs["user_id"])
            output = run_agent(inputs, world, "fixed")
            events = [{"event_id": f"t-{seq}", "order": seq, "kind": "tool_call", "details": event}
                      for seq, event in enumerate(world.trace, 1)]
            return {"ok": True, "payload": {"value": output}, "events": events, "snapshot": {"cart": world.data["cart"]},
                    "usage": {"elapsed": 3}, "attachments": []}
        output = {"received": inputs, "conversation": payload.get("conversation"), "history": payload.get("history")}
        scenario = payload.get("scenario")
        if scenario == "echo_auth":
            output["auth"] = token
        if scenario == "json_null":
            output = None
        response = {"ok": True, "payload": {"value": output}, "usage": {"elapsed": 7, "tokens": 8, "cost": 0.01}}
        if scenario == "empty_trace":
            response["events"] = []
        if scenario == "invalid_trace":
            response["events"] = [{"id": "bad"}]
        if scenario == "evidence":
            response["attachments"] = [{"id": "sample", "kind": "text", "version": "1",
                                        "ref": "mock://sample", "readable": True}]
            response["snapshot"] = {"counter": 1}
        if scenario == "missing":
            response.pop("payload")
        if scenario == "result_failure":
            response["ok"] = False
        return response

    def do_POST(self):
        if self.path not in ("/api/chat", "/api/tasks"):
            return self.respond(404, {})
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 512 * 1024:
            return self.respond(413, {})
        try:
            payload = json.loads(self.rfile.read(length))
        except ValueError:
            return self.respond(400, {})
        if not isinstance(payload, dict):
            return self.respond(400, {})
        self.server.requests.append((self.path, payload))
        scenario = payload.get("scenario")
        if scenario == "slow_post":
            sleep(0.35)
        if scenario == "rate_limit":
            return self.respond(429, {})
        if scenario == "server_error":
            return self.respond(500, {})
        if scenario == "bad_json":
            return self.respond(200, b"{broken", "text/plain")
        if scenario == "text":
            return self.respond(200, "模拟纯文本".encode(), "text/plain")
        if scenario == "huge":
            return self.respond(200, b"a" * (513 * 1024), "text/plain")
        if scenario == "redirect":
            self.send_response(307)
            self.send_header("Location", "/api/chat")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        if self.path == "/api/chat":
            return self.respond(200, self.result(payload))
        if scenario == "missing_id":
            return self.respond(202, {})
        task = f"mock-{len(self.server.tasks) + 1}"
        self.server.tasks[task] = {"scenario": scenario, "polls": 0, "result": self.result(payload)}
        return self.respond(202, {"task": {"key": task}})

    def do_GET(self):
        parts = self.path.split("/")
        if len(parts) not in (4, 5) or parts[1:3] != ["api", "tasks"] or parts[3] not in self.server.tasks:
            return self.respond(404, {})
        task = self.server.tasks[parts[3]]
        if len(parts) == 5 and parts[4] == "result":
            return self.respond(200, task["result"])
        if len(parts) != 4:
            return self.respond(404, {})
        task["polls"] += 1
        if task["scenario"] == "retry_get" and task["polls"] == 1:
            self.close_connection = True
            return
        if task["scenario"] == "async_failure":
            return self.respond(200, {"phase": "error", "reason": {"code": "mock_task_failure"}})
        if task["scenario"] == "needs_input":
            return self.respond(200, {"phase": "input"})
        if task["scenario"] == "async_timeout" or task["polls"] < 3:
            return self.respond(200, {"phase": "pending" if task["polls"] == 1 else "processing"})
        return self.respond(200, {"phase": "success", **task["result"]})


def create_mock(port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), MockHandler)
    server.worlds = shopping_worlds()
    server.requests = []
    server.tasks = {}
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8787, type=int)
    args = parser.parse_args()
    with create_mock(args.port) as mock:
        print(f"Mock Agent: http://127.0.0.1:{mock.server_port}", flush=True)
        mock.serve_forever()
