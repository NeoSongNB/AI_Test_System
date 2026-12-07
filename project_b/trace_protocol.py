"""Collector v1 validation and sanitization at the evidence boundary."""

from hashlib import sha256
from hmac import compare_digest
import json
import os
import re
import threading
from time import monotonic

from sdk.python.src.project_b_agent_sdk.schema import (
    MAX_EVENTS, MAX_REQUEST_BYTES, encode, reject_constant, validate_id, validate_trace,
)

from .store import ApiError

REDACTED = "[REDACTED]"
SENSITIVE = re.compile(
    r"(?:^key$|apikey|accesskey|privatekey|clientkey|sessionkey|signingkey|authorization|cookie|password|passwd|passphrase|token|secret|credentials?|pwd)$"
)
SECRET_TEXT = re.compile(
    r"""(?ix)\b(?:bearer|basic)\s+[\w+/=.~:-]+|\b(?:api[-_ ]?key|[\w-]*token|password|"""
    r"""passwd|secret|authorization|cookie)\s*["']?\s*[:=]\s*(?:(?:bearer|basic)\s+[\w+/=.~:-]+|"[^"]*"|'[^']*'|[^\s,;}]+)"""
)
# Numeric metrics are not credentials even if their names end in "token".
TOKEN_METRICS = {"inputtoken", "outputtoken", "totaltoken", "prompttoken", "completiontoken"}
KEY_FORMAT = re.compile(r"[!-~]{1,1024}")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def decode(raw):
    value = json.loads(raw.decode("utf-8"), parse_constant=reject_constant, object_pairs_hook=unique_keys)
    encode(value)  # Reject non-finite numeric overflow and invalid Unicode as well.
    return value


def validate_batch(batch):
    if (not isinstance(batch, dict) or set(batch) != {"traces"} or not isinstance(batch["traces"], list)
            or not 1 <= len(batch["traces"]) <= MAX_EVENTS):
        raise ValueError("invalid batch")
    count = 0
    for trace in batch["traces"]:
        validate_trace(trace)
        count += len(trace["spans"]) + ("end" in trace)
    if count > MAX_EVENTS:
        raise ValueError("too many records")


def scrub(value, secrets=()):
    if isinstance(value, str):
        value = SECRET_TEXT.sub(REDACTED, value)
        for secret in secrets:
            if secret and (len(secret) >= 8 or value == secret):
                value = value.replace(secret, REDACTED)
        return value
    if isinstance(value, list):
        return [scrub(item, secrets) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", key.lower())
            safe_key = scrub(key, secrets)
            if safe_key != key:
                continue
            if SENSITIVE.search(normalized) and not (normalized in TOKEN_METRICS and type(item) in (int, float)):
                result[key] = REDACTED
            elif normalized not in {"chainofthought", "internalreasoning", "privatechainofthought"}:
                result[key] = scrub(item, secrets)
        return result
    return value


def scrub_wire(item, secrets):
    """Preserve protocol structure while sanitizing user-authored content."""
    result = dict(item)
    if "agent_version" in item:
        result["agent_version"] = scrub(item["agent_version"], secrets)
    if "metadata" in item:
        result["metadata"] = scrub(item["metadata"], secrets)
    result["spans"] = [
        {key: scrub(value, secrets) if key in ("name", "type", "metadata", "input", "output", "error") else value
         for key, value in span.items()} for span in item["spans"]
    ]
    return result


def leaks_identity(value, secrets):
    return value is not None and any(secret and (value == secret or len(secret) >= 8 and secret in value)
                                     for secret in secrets)


def collector_error(status, code, message):
    return ApiError(status, code, message)


def invalid_upload():
    return collector_error(400, "INVALID_REQUEST", "Malformed JSON or Trace v1 data.")


def read_upload(handler, maximum=MAX_REQUEST_BYTES):
    media = handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise collector_error(415, "UNSUPPORTED_MEDIA_TYPE", "Expected application/json.")
    lengths = handler.headers.get_all("Content-Length", [])
    if len(lengths) != 1 or re.fullmatch(r"[0-9]{1,12}", lengths[0]) is None or handler.headers.get("Transfer-Encoding"):
        raise invalid_upload()
    length = int(lengths[0])
    if length > maximum:
        raise collector_error(413, "REQUEST_TOO_LARGE", "Request exceeds the byte limit.")
    if not length:
        raise invalid_upload()
    handler.connection.settimeout(5)
    try:
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise invalid_upload()
        handler.trace_body_consumed = True
        return decode(raw)
    except TimeoutError as exc:
        raise collector_error(408, "INVALID_REQUEST", "Request body timed out.") from exc
    except (ValueError, RecursionError) as exc:
        raise invalid_upload() from exc


class CollectorAccess:
    """Resolve per-Agent key references once and throttle authenticated producers."""

    def __init__(self):
        refs = json.loads(os.getenv("PROJECT_B_TRACE_KEY_REFS", "{}"))
        if not isinstance(refs, dict):
            raise ValueError("PROJECT_B_TRACE_KEY_REFS must be a JSON object")
        secrets = {}
        for agent, ref in refs.items():
            validate_id(agent)
            if not isinstance(ref, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", ref):
                raise ValueError("Invalid Trace Collector environment reference")
            value = os.getenv(ref, "")
            if not KEY_FORMAT.fullmatch(value):
                raise ValueError("Missing or invalid Trace Collector credential")
            secrets[agent] = value
        if len(set(secrets.values())) != len(secrets):
            raise ValueError("Each Agent requires a distinct Trace Collector credential")
        self.secrets = secrets
        self.lock = threading.Lock()
        self.windows = {}

    def authenticate(self, handler):
        keys = handler.headers.get_all("X-API-Key", [])
        matches = set()
        if len(keys) == 1 and KEY_FORMAT.fullmatch(keys[0]) is not None:
            matches = {agent for agent, secret in self.secrets.items() if compare_digest(keys[0], secret)}
        if not matches:
            raise collector_error(401, "UNAUTHORIZED", "Invalid Collector credential.")
        with self.lock:
            window = int(monotonic() // 60)
            current, count = self.windows.get(keys[0], (window, 0))
            count = count + 1 if current == window else 1
            self.windows[keys[0]] = window, count
            if count > 600:
                raise collector_error(429, "RATE_LIMITED", "Collector request rate exceeded.")
        return matches

    def authorize(self, batch, allowed, agents):
        try:
            validate_batch(batch)
        except (ValueError, RecursionError, OverflowError) as exc:
            raise invalid_upload() from exc
        registered = {entry["agent_id"] for entry in agents.list()}
        for trace in batch["traces"]:
            if trace["agent_id"] not in allowed or trace["agent_id"] not in registered:
                raise collector_error(401, "UNAUTHORIZED", "Credential is not assigned to this Agent.")
            identifiers = [trace.get(key) for key in ("agent_id", "trace_id", "run_id", "trial_id")]
            for span in trace["spans"]:
                identifiers.extend((span["span_id"], span["parent_span_id"]))
            # Structural identifiers cannot be redacted without changing identity or edges.
            if any(leaks_identity(value, self.secrets.values()) for value in identifiers):
                raise invalid_upload()
