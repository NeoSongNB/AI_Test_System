"""Deterministic local Agent for the real Trace Collector demo."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Lock
from time import sleep
from uuid import uuid4

import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sdk.python.src.project_b_agent_sdk import Client


def create_demo(collector, identities, port=0):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def send(self, status, payload):
            data = json.dumps(payload).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass

        def do_POST(self):
            mode = self.path.lstrip("/")
            if mode not in self.server.handlers:
                self.send(404, {})
                return
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            headers = dict(self.headers.items())
            args = (mode, headers, data.get("message", "sample"))
            if mode == "sync":
                self.send(200, self.server.execute(*args))
                return
            task = uuid4().hex
            with self.server.lock:
                self.server.tasks[task] = self.server.pool.submit(self.server.execute, *args)
            self.send(200, {"task_id": task})

        def do_GET(self):
            if self.path == "/health":
                self.send(200, {"status": "ok"})
                return
            task = self.path.removeprefix("/tasks/")
            with self.server.lock:
                future = self.server.tasks.get(task)
            if future is None:
                self.send(404, {})
            elif not future.done():
                self.send(200, {"status": "running"})
            else:
                self.send(200, {"status": "completed", **future.result()})

    return DemoServer(("127.0.0.1", port), Handler, collector, identities)


class DemoServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, collector, identities):
        super().__init__(address, handler)
        self.lock = Lock()
        self.tasks = {}
        self.capture_headers = []
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.clients = {mode: Client(endpoint=collector, api_key=key, agent_id=agent_id, agent_version="demo-1",
                                     capture_input=True, capture_output=True, capture_error=True,
                                     flush_interval=0.02, max_retries=0)
                        for mode, (agent_id, key) in identities.items()}
        self.handlers = {mode: self.instrument(client) for mode, client in self.clients.items()}

    @staticmethod
    def instrument(client):
        from concurrent.futures import ThreadPoolExecutor
        from contextvars import copy_context

        @client.trace("查找商品目录", "retrieval")
        def retrieve():
            sleep(0.025)
            return {"status": "observed", "documents": [{"id": "catalog", "version": "demo"}]}

        @client.trace("检查库存", "tool", metadata={"tool_name": "inventory"})
        def inventory():
            sleep(0.04)
            raise LookupError("demo inventory lookup unavailable")

        @client.trace("整理回复", "node")
        def respond(message):
            sleep(0.01)
            return {"message": message, "status": "observed"}

        @client.trace("处理购物请求", "agent", metadata={"token_usage": {"total_tokens": 7}})
        def run(message):
            with ThreadPoolExecutor(max_workers=2) as workers:
                found = workers.submit(copy_context().run, retrieve)
                stock = workers.submit(copy_context().run, inventory)
                found.result()
                try:
                    stock.result()
                except LookupError:
                    pass
            return respond(message)

        return run

    def execute(self, mode, headers, message):
        with self.lock:
            self.capture_headers.append(headers)
        client, run = self.clients[mode], self.handlers[mode]
        with client.trace_context_from_headers(headers):
            output = run(message)
        client.flush(2)
        return {"output": output, "observation": {"trace": [
            {"id": "inventory-response", "seq": 1, "type": "tool", "data": {"name": "inventory-response"}}
        ]}}

    def server_close(self):
        super().server_close()
        self.pool.shutdown(wait=True)
        for client in self.clients.values():
            client.close()


def demo_config(port, mode, identity):
    result = {"agent_id": identity, "name": "Trace Demo " + mode, "adapter_type": mode + "_http",
              "base_url": f"http://127.0.0.1:{port}", "session_mode": "session_id",
              "request": {"path": "/" + mode, "input_mapping": {"message": "turn.input.message"},
                          "session_field": "session"},
              "response": {"output_path": "$.output", "evidence": {"trace_path": "$.observation.trace"}}}
    if mode == "async":
        result["async"] = {"task_id_path": "$.task_id", "status_path": "/tasks/{task_id}",
                           "status_field": "$.status", "status_mapping": {"running": "running", "completed": "completed", "failed": "failed"},
                           "poll_interval_ms": 30}
    return result


def demo_suite():
    return {"suite_id": "trace-demo", "title": "Trace SDK 购物 Demo", "cases": [
        {"case_id": "shopping", "title": "检查购物目录与库存", "input": {"message": "检查商品"},
         "checks": [
             {"check_id": "evidence-sdk", "dimension": "retrieval", "type": "equals", "required": True,
              "source": "trace_spans[0].name", "expected": "未记录的节点"},
             {"check_id": "outcome", "dimension": "result", "type": "equals", "required": True,
              "source": "output.status", "expected": "observed"},
         ]},
    ]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--collector", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    settings = {mode: ("trace-demo-" + mode, os.environ["PROJECT_B_TRACE_DEMO_" + mode.upper()])
                for mode in ("sync", "async")}
    with create_demo(args.collector, settings, args.port) as server:
        print(f"Agent: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
