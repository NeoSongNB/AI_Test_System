"""Read-only, model-backed example external Agent with Project B Trace SDK.

No bundled model credentials, provider, or fake fallback. The operator explicitly
configures an approved Chat Completions endpoint. The default listener is local.
"""

import argparse
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
import os
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from project_b_agent_sdk import Client, RUN_HEADER, TRACE_HEADER, TRIAL_HEADER


AGENT_ID = "reference-faq-agent"
CORRELATION_HEADERS = {name.lower() for name in (RUN_HEADER, TRACE_HEADER, TRIAL_HEADER)}
FAQ = {
    "library": {
        "source_id": "demo-library-1",
        "text": "示例校园图书馆周三开放时间为 09:00–18:00。进入图书馆需要校园卡。",
    },
    "helpdesk": {
        "source_id": "demo-helpdesk-1",
        "text": "示例校园 IT 服务台工作日开放时间为 10:00–16:00。可通过服务台处理校园账号问题。",
    },
}
MAX_BODY = 64 * 1024
MAX_MODEL_RESPONSE = 512 * 1024
MAX_ANSWER = 8_000


def registration(port=8788, origin=None, agent_id=AGENT_ID):
    return {
        "agent_id": agent_id,
        "name": "Reference FAQ Agent (model-backed)",
        "adapter_type": "sync_http",
        "base_url": origin or f"http://127.0.0.1:{port}",
        "session_mode": "stateless",
        "auth": {"type": "none"},
        "request": {
            "path": "/api/answer",
            "input_mapping": {"message": "turn.input.message", "topic": "turn.input.topic"},
        },
        "response": {
            "output_path": "$.output",
            "answer_path": "$.output.message",
            "success_condition": {"path": "$.ok", "equals": True},
            "evidence": {
                "metrics_mapping": {
                    "agent_elapsed_ms": "$.usage.elapsed_ms",
                    "agent_tokens": "$.usage.total_tokens",
                }
            },
        },
        "timeout": {"request_timeout_ms": 60_000, "execution_timeout_ms": 65_000},
    }


class ModelUnavailable(RuntimeError):
    """The configured model did not provide a usable response."""


def validate_model_endpoint(value):
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        raise ValueError("Set PROJECT_B_EXAMPLE_MODEL_ENDPOINT to an approved full Chat Completions URL")
    endpoint = urlsplit(value)
    if (endpoint.scheme not in {"http", "https"} or not endpoint.hostname
            or endpoint.username is not None or endpoint.password is not None
            or endpoint.fragment or endpoint.query or not endpoint.path.endswith("/chat/completions")):
        raise ValueError("Expected a full HTTP(S) Chat Completions endpoint without credentials or query")
    # Force evaluation of the port to reject invalid values at startup.
    if endpoint.port == 0:
        raise ValueError("Invalid model endpoint port")
    if endpoint.scheme == "http":
        try:
            loopback = ip_address(endpoint.hostname).is_loopback
        except ValueError:
            loopback = endpoint.hostname.lower() == "localhost"
        if not loopback:
            raise ValueError("Plain HTTP is allowed only for a local model")
    return endpoint


def token_usage(payload):
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return {}
    fields = {"prompt_tokens": "input_tokens", "completion_tokens": "output_tokens",
              "total_tokens": "total_tokens"}
    result = {target: usage[source] for source, target in fields.items()
              if type(usage.get(source)) is int and 0 <= usage[source] <= 2**53}
    if "total_tokens" not in result and {"input_tokens", "output_tokens"} <= result.keys():
        total = result["input_tokens"] + result["output_tokens"]
        if total <= 2**53:
            result["total_tokens"] = total
    return result


class ChatCompletionsModel:
    """Single non-streaming completion with no retries, no redirects and bounded I/O."""

    def __init__(self, endpoint, model_name, api_key=None):
        self.endpoint = validate_model_endpoint(endpoint)
        if not isinstance(model_name, str) or not model_name.strip():
            raise ValueError("Set PROJECT_B_EXAMPLE_MODEL_NAME to the deployed model name")
        self.model_name = model_name
        self.api_key = api_key

    def __call__(self, message, document):
        endpoint = self.endpoint
        connection = (HTTPSConnection if endpoint.scheme == "https" else HTTPConnection)(
            endpoint.hostname, endpoint.port, timeout=40)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = {"model": self.model_name, "stream": False, "messages": [
            {"role": "system", "content": "仅依据提供的虚构校园 FAQ 回答，不确定时明确说明。"},
            {"role": "user", "content": f"资料：{document}\n问题：{message}"},
        ]}
        try:
            connection.request("POST", endpoint.path, json.dumps(body, ensure_ascii=False).encode(), headers)
            with connection.getresponse() as response:
                if response.status != 200:
                    raise ModelUnavailable(f"Configured model returned HTTP {response.status}")
                raw = response.read(MAX_MODEL_RESPONSE + 1)
            if len(raw) > MAX_MODEL_RESPONSE:
                raise ModelUnavailable("Configured model response exceeds size limit")
            payload = json.loads(raw)
            answer = payload["choices"][0]["message"]["content"]
            if not isinstance(answer, str) or not answer.strip() or len(answer) > MAX_ANSWER:
                raise ModelUnavailable("Configured model returned unusable answer")
            return answer, token_usage(payload)
        except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError) as exc:
            # Do not include provider response bodies or credentials in exceptions.
            raise ModelUnavailable("Configured model request failed or response was invalid") from exc
        finally:
            connection.close()


def trace_metadata(headers):
    """A normal direct business invocation is online; evaluation keeps scheduler IDs."""
    if any(key.lower() in CORRELATION_HEADERS for key in headers):
        return None
    return {"traffic_source": "online", "task_id": uuid4().hex,
            "task_type": "reference-faq", "environment_id": "local-example", "task_phase": "final"}


def instrument(client, model):
    @client.trace("lookup_faq", "tool", metadata={"tool_name": "lookup_faq"})
    def retrieve(topic):
        return FAQ[topic]

    @client.trace("answer_with_model", "llm", metadata={"model_name": model.model_name})
    def complete(message, document):
        answer, usage = model(message, document)
        if usage:
            client.set_span_metadata({"token_usage": usage})
        return answer, usage

    @client.trace("grounded_faq", "skill", metadata={"skill_name": "grounded_faq"})
    def grounded_faq(message, topic):
        document = retrieve(topic)
        reply, usage = complete(message, document["text"])
        return document["source_id"], reply, usage

    @client.trace("answer_faq", "agent")
    def run(message, topic):
        started = monotonic()
        source_id, reply, usage = grounded_faq(message, topic)
        if usage:
            client.set_span_metadata({"token_usage": usage})
        return {"status": "answered", "source_id": source_id, "message": reply,
                "usage": {**usage, "elapsed_ms": int((monotonic() - started) * 1000)}}

    return run


def read_request(handler):
    if handler.headers.get_content_type() != "application/json":
        raise ValueError("Expected JSON")
    lengths = handler.headers.get_all("Content-Length", [])
    if (handler.headers.get("Transfer-Encoding") or len(lengths) != 1 or not lengths[0].isascii()
            or not lengths[0].isdecimal() or len(lengths[0]) > 9):
        raise ValueError("Invalid Content-Length")
    size = int(lengths[0])
    if not 0 < size <= MAX_BODY:
        raise ValueError("Request too large or empty")
    raw = handler.rfile.read(size)
    if len(raw) != size:
        raise ValueError("Incomplete request")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or set(payload) != {"message", "topic"}:
        raise ValueError("Expected message and topic")
    message, topic = payload["message"], payload["topic"]
    if (not isinstance(message, str) or not 0 < len(message.strip()) <= 4_000
            or not isinstance(topic, str) or topic not in FAQ):
        raise ValueError("Invalid message or unknown FAQ topic")
    return message, topic


def create_server(port, client, model):
    run = instrument(client, model)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, payload):
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except ConnectionError:
                pass

        def do_GET(self):
            # Health checks do not invoke the model or imply model reachability.
            if self.path == "/health":
                self.reply(200, {"status": "ok"})
            else:
                self.reply(404, {"error": "unknown route"})

        def do_POST(self):
            if self.path != "/api/answer":
                self.reply(404, {"error": "unknown route"})
                return
            self.connection.settimeout(5)
            try:
                message, topic = read_request(self)
            except (ValueError, OSError):
                self.reply(400, {"error": "Expected a supported FAQ topic and non-empty message"})
                return
            try:
                with client.trace_context_from_headers(self.headers, metadata=trace_metadata(self.headers)):
                    result = run(message, topic)
            except ModelUnavailable:
                result = None
            finally:
                # Best effort; the Collector must be inspected for proof of delivery.
                client.flush(2)
            if result is None:
                self.reply(502, {"ok": False, "error": "Configured model unavailable or invalid response"})
                return
            self.reply(200, {"ok": True, "output": {key: result[key] for key in ("status", "source_id", "message")},
                             "usage": result["usage"]})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--print-config", action="store_true", help="Print registration JSON without invoking a model")
    args = parser.parse_args()
    agent_id = os.environ.get("PROJECT_B_AGENT_ID", AGENT_ID)
    if args.print_config:
        print(json.dumps(registration(args.port, agent_id=agent_id), ensure_ascii=False, indent=2))
        return
    try:
        model = ChatCompletionsModel(os.environ.get("PROJECT_B_EXAMPLE_MODEL_ENDPOINT"),
                                     os.environ.get("PROJECT_B_EXAMPLE_MODEL_NAME"),
                                     os.environ.get("PROJECT_B_EXAMPLE_MODEL_API_KEY"))
        endpoint = os.environ.get("PROJECT_B_TRACE_ENDPOINT")
        key = os.environ.get("PROJECT_B_TRACE_API_KEY")
        if bool(endpoint) != bool(key):
            raise ValueError("Collector endpoint and API key must be configured together")
        capture = os.environ.get("PROJECT_B_EXAMPLE_CAPTURE_IO") == "1"
        client = Client(endpoint, key, enabled=bool(endpoint and key), agent_id=agent_id,
                        agent_version=os.environ.get("PROJECT_B_AGENT_VERSION", "1"),
                        capture_input=capture, capture_output=capture)
    except ValueError as exc:
        parser.error(str(exc))
    with client, create_server(args.port, client, model) as server:
        print(f"Reference Agent: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
