"""Fictional inputs and a loopback-only judge for the Phase 1 acceptance run."""

import json
import os
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch


def check(check_id, dimension, kind, source, **params):
    return {"check_id": check_id, "dimension": dimension, "type": kind,
            "source": source, "required": True, **params}


def fixture_cases():
    return [
        {"case_id": "interrupted", "title": "Fixture · 模拟执行异常", "input": {"message": "模拟一次请求"},
         "checks": [check("failed", "reliability", "equals", "execution.error.code", expected="HTTP_TIMEOUT"),
                    check("response", "result", "exists", "output.answer")]},
        {"case_id": "single", "title": "Fixture · 单轮问答", "input": {"message": "请回复确认"},
         "checks": [check("answer", "result", "equals", "output", expected="已确认"),
                    check("latency", "efficiency", "lte", "metrics.agent_elapsed_ms", expected=200),
                    check("minimum-time", "efficiency", "gte", "execution.elapsed_ms", expected=0),
                    check("observed", "retrieval", "length_equals", "trace", expected=0),
                    check("unused", "security", "exists", "trace[0]", applicable=False)]},
        {"case_id": "multi", "title": "Fixture · 多轮上下文",
         "turns": [{"message": "记住代号 N7"}, {"message": "刚才的代号是什么？"}],
         "expected": {"expected_code": "N7"},
         "checks": [check("context", "process", "contains", "turn:1.output.answer", expected_ref="expected.expected_code"),
                    check("quality", "evidence", "judge", "turns[1].output.answer",
                          criterion="结合两轮对话核对最后回答是否准确且简明。")]},
        {"case_id": "structure", "title": "Fixture · 结构化结果", "input": {"message": "列出三项"},
         "expected": {"count": 3},
         "checks": [check("count", "result", "length_equals", '$.output["items.list"]', expected_ref="count"),
                    check("no-empty", "result", "not_contains", '$.output["items.list"]', expected=""),
                    check("unavailable", "process", "exists", "trace[0]"),
                    check("explicit-null", "evidence", "equals", "output.optional", expected=None)]},
        {"case_id": "disabled", "title": "Fixture · 停用用例", "input": "不会执行", "checks": [], "enabled": False},
    ]


def fixture_suite():
    return {"suite_id": "phase1-fixture", "version": "1", "name": "Fixture · 通用评测验收",
            "description": "虚构输入、执行记录和裁判结果", "domain": "engine-test", "cases": fixture_cases()}


def fixture_records():
    return [
        {"case_id": "interrupted", "data_kind": "fixture",
         "execution": {"status": "failed", "error": {"code": "HTTP_TIMEOUT", "message": "Fixture 模拟超时"}},
         "observation": {"trace": False, "input_output": False}, "trace": []},
        {"case_id": "single", "data_kind": "fixture", "output": "已确认", "trace": [],
         "metrics": {"agent_elapsed_ms": 41}},
        {"case_id": "multi", "data_kind": "fixture", "output": {"answer": "N7"}, "metrics": {"agent_elapsed_ms": 67},
         "turns": [{"turn_index": 0, "input": {"message": "记住代号 N7"}, "output": {"answer": "已记住"}},
                   {"turn_index": 1, "input": {"message": "刚才的代号是什么？"}, "output": {"answer": "N7"}}],
         "trace": [{"id": "evt-1", "seq": 0, "type": "turn_completed", "data": {"turn": 1, "nested": [True, None]}}]},
        {"case_id": "structure", "data_kind": "fixture", "repeat_index": 0, "output": {"items.list": ["甲", "乙"], "optional": None},
         "trace": [], "observation": {"trace": False}, "metrics": {"agent_elapsed_ms": 70}},
        {"case_id": "structure", "data_kind": "fixture", "repeat_index": 1, "output": {"items.list": ["甲", "乙", "丙"], "optional": None},
         "trace": [], "observation": {"trace": False}, "metrics": {"agent_elapsed_ms": 83}},
    ]


@contextmanager
def judge_fixture(*, response_override=None, api="chat_completions"):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if api == "responses":
                message = json.loads(body["input"][0]["content"][0]["text"])
                calls.append((self.path, body, message))
            else:
                message = json.loads(body["messages"][-1]["content"])
                calls.append((self.path, body["model"], message))
            reply = {"check_id": message["check_id"], "status": "pass", "score": 0.92,
                     "reason": "Fixture 依据第二轮回答评分。", "evidence_refs": [message.get("image_refs", message["allowed_refs"])[0]]}
            content = json.dumps(reply, ensure_ascii=False) if response_override is None else response_override
            if api == "responses":
                response = {"status": "completed", "output": [
                    {"type": "reasoning", "summary": []},
                    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": content}]},
                ], "usage": {"input_tokens": 200, "output_tokens": 50, "total_tokens": 250}}
            else:
                response = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250}}
            raw = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    worker.start()
    try:
        env = {"PROJECT_B_JUDGE_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
               "PROJECT_B_JUDGE_API": api, "PROJECT_B_JUDGE_MODEL": "fixture-judge", "PROJECT_B_JUDGE_API_KEY": "fixture-judge-key",
               "PROJECT_B_JUDGE_INPUT_PER_MILLION": "2", "PROJECT_B_JUDGE_OUTPUT_PER_MILLION": "4",
               "PROJECT_B_JUDGE_CURRENCY": "CNY"}
        with patch.dict(os.environ, env, clear=True):
            yield calls
    finally:
        server.shutdown()
        worker.join()
        server.server_close()
