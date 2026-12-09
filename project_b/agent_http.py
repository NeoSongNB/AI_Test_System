"""Restricted HTTP transport for registered Agents."""

from contextlib import closing
from dataclasses import dataclass
import http.client
from ipaddress import ip_address
import json
from queue import Empty, Queue
import socket
import ssl
from threading import BoundedSemaphore, Thread, Timer
from time import monotonic

from .settings import setting
from .agent_registry import base_url
from .mapping import validate_depth


MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 512 * 1024
DNS_SLOTS = BoundedSemaphore(4)
BLOCKED_HOSTS = {"metadata", "metadata.google.internal", "instance-data", "instance-data.ec2.internal"}
BLOCKED_IPS = {"169.254.169.254", "169.254.170.2", "100.100.100.200", "168.63.129.16", "fd00:ec2::254"}


class AgentError(RuntimeError):
    def __init__(self, code, message, *, uncertain=False, retryable=False, details=None):
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain
        self.retryable = retryable
        self.details = details

    def record(self):
        value = {"code": self.code, "message": str(self)}
        if self.uncertain:
            value["outcome_uncertain"] = True
        if self.details is not None:
            value["details"] = self.details
        return value


def remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def resolve(host, port, deadline):
    if not DNS_SLOTS.acquire(timeout=remaining(deadline)):
        raise TimeoutError
    replies = Queue(1)

    def lookup():
        try:
            replies.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as exc:
            replies.put(exc)
        finally:
            DNS_SLOTS.release()

    try:
        Thread(target=lookup, daemon=True).start()
    except RuntimeError:
        DNS_SLOTS.release()
        raise
    try:
        addresses = replies.get(timeout=remaining(deadline))
    except Empty as exc:
        raise TimeoutError from exc
    if isinstance(addresses, OSError):
        raise addresses
    return addresses


def trusted_private(origin):
    entries = setting("PROJECT_B_AGENT_ALLOWED_ORIGINS").split(",")
    return any(entry.strip().lower().rstrip("/") == origin.geturl().lower() for entry in entries)


def permitted(origin, addr):
    ip = ip_address(addr)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if (str(ip) in BLOCKED_IPS or ip.is_unspecified or ip.is_multicast or ip.is_link_local
            or ip.is_reserved and not ip.is_loopback):
        return False
    if origin.hostname == "localhost":
        return ip.is_loopback
    if origin.hostname in {"127.0.0.1", "::1"}:
        return str(ip) == origin.hostname
    if ip.is_loopback:
        return trusted_private(origin)
    return ip.is_global or trusted_private(origin)


def check_origin(origin):
    host = origin.hostname.lower().rstrip(".")
    if host in BLOCKED_HOSTS or any(host.endswith("." + name) for name in BLOCKED_HOSTS):
        raise AgentError("AGENT_TARGET_BLOCKED", "禁止访问此 Agent 目标。")
    try:
        ip_address(host)
    except ValueError:
        return
    if not permitted(origin, host):
        raise AgentError("AGENT_TARGET_BLOCKED", "禁止访问此 Agent 目标。")


def connect(origin, deadline):
    check_origin(origin)
    tls = origin.scheme == "https"
    port = origin.port or (443 if tls else 80)
    addresses = resolve(origin.hostname, port, deadline)
    if not addresses or any(not permitted(origin, entry[4][0]) for entry in addresses):
        raise AgentError("AGENT_TARGET_BLOCKED", "Agent 地址解析到了未授权的网络目标。")
    for family, kind, protocol, _, address in addresses:
        stream = socket.socket(family, kind, protocol)
        try:
            stream.settimeout(remaining(deadline))
            stream.connect(address)
            if tls:
                context = ssl.create_default_context()
                stream.settimeout(remaining(deadline))
                stream = context.wrap_socket(stream, server_hostname=origin.hostname)
            return stream
        except ssl.SSLError:
            stream.close()
            raise
        except OSError:
            stream.close()
            remaining(deadline)
    raise ConnectionError


def stop_socket(stream):
    try:
        stream.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


@dataclass
class HttpResponse:
    status: int
    data: object


class AgentTransport:
    def __init__(self, config, secret, deadline, trace_headers=None):
        self.origin = base_url(config["base_url"])
        self.deadline = deadline
        self.timeout = config["timeout"]["request_timeout_ms"] / 1000
        self.headers = {"Accept": "application/json, text/plain", "Accept-Encoding": "identity", "Connection": "close"}
        auth = config["auth"]
        if auth["type"] == "bearer_env":
            self.headers["Authorization"] = "Bearer " + secret
        elif auth["type"] == "api_key_env":
            self.headers[auth["header"]] = secret
        self.last_status = None
        self.elapsed_ms = 0

        self.headers.update(trace_headers or {})

    def request(self, method, path, body=None, fmt="json"):
        self.last_status = None
        payload = None
        headers = dict(self.headers)
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            if len(payload) > MAX_REQUEST_BYTES:
                raise AgentError("REQUEST_TOO_LARGE", "Agent 请求超过 256 KiB。")
            headers["Content-Type"] = "application/json; charset=utf-8"
        started = monotonic()
        deadline = min(started + self.timeout, self.deadline)
        sent = False
        try:
            with closing(self.connection(deadline)) as connection:
                stream = connection.sock
                timer = Timer(remaining(deadline), stop_socket, args=(stream,))
                timer.daemon = True
                timer.start()
                try:
                    sent = True
                    connection.request(method, path, payload, headers)
                    with connection.getresponse() as response:
                        self.last_status = response.status
                        self.check_status(response.status, method)
                        if response.length is not None and response.length > MAX_RESPONSE_BYTES:
                            raise AgentError("RESPONSE_TOO_LARGE", "Agent 响应超过 512 KiB。", uncertain=method == "POST")
                        raw = response.read(MAX_RESPONSE_BYTES + 1)
                        if response.length:
                            raise http.client.IncompleteRead(b"", response.length)
                    remaining(deadline)
                finally:
                    timer.cancel()
                    stream.close()
        except (OSError, http.client.HTTPException) as exc:
            uncertain = method == "POST" and sent
            if isinstance(exc, TimeoutError) or monotonic() >= deadline:
                if method == "GET" and monotonic() >= self.deadline:
                    raise AgentError("AGENT_EXECUTION_TIMEOUT", "等待外部任务超过执行时限。") from exc
                raise AgentError("AGENT_TIMEOUT", "Agent HTTP 请求超时。", uncertain=uncertain, retryable=True) from exc
            raise AgentError("AGENT_CONNECTION_ERROR", "无法完成与 Agent 的 HTTP 连接。",
                             uncertain=uncertain, retryable=not isinstance(exc, ssl.SSLError)) from exc
        finally:
            self.elapsed_ms += round((monotonic() - started) * 1000)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise AgentError("RESPONSE_TOO_LARGE", "Agent 响应超过 512 KiB。", uncertain=method == "POST")
        try:
            content = raw.decode("utf-8")
            if fmt == "json":
                content = json.loads(content, parse_constant=invalid_constant)
                validate_depth(content)
                json.dumps(content, ensure_ascii=False, allow_nan=False).encode("utf-8")
            return HttpResponse(self.last_status, content)
        except (ValueError, RecursionError) as exc:
            raise AgentError("RESPONSE_PARSE_ERROR", "Agent 响应不是有效的 UTF-8 数据或 JSON。",
                             uncertain=method == "POST") from exc

    def connection(self, deadline):
        connection = http.client.HTTPConnection(self.origin.hostname, self.origin.port or (
            443 if self.origin.scheme == "https" else 80), timeout=remaining(deadline))
        connection.sock = connect(self.origin, deadline)
        connection.auto_open = False
        return connection

    @staticmethod
    def check_status(status, method):
        if 200 <= status < 300:
            return
        if status == 429:
            raise AgentError("AGENT_RATE_LIMITED", "Agent 返回 HTTP 429。")
        if 300 <= status < 400:
            raise AgentError("AGENT_REDIRECT_BLOCKED", "Agent 返回 HTTP 重定向。")
        if status >= 500:
            raise AgentError("AGENT_SERVER_ERROR", "Agent 返回 HTTP 5xx。", uncertain=method == "POST")
        raise AgentError("AGENT_HTTP_ERROR", "Agent 返回非成功 HTTP 状态。")


def invalid_constant(value):
    raise ValueError("Invalid JSON constant")
