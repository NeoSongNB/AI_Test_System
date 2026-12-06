"""Bounded JSON normalization and redaction before enqueueing."""

from asyncio import CancelledError
from itertools import islice
import math
import re

from .schema import MAX_FIELD_BYTES, encode

_MARKER = "_trace_sdk"
_REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"(?:apikey|accesskey|password|passwd|passphrase|token|secret|authorization|cookie|"
    r"credential(?:s)?|privatekey|clientkey|sessionkey|signingkey|pwd)$"
)
_SENSITIVE_TEXT = re.compile(
    r"(?i)\b(?:bearer|basic)\s+[\w+/=.~:-]+|"
    r"""\b(?:api[-_ ]?key|[\w-]*token|password|passwd|secret|authorization|cookie)\s*"""
    r"""["']?\s*[:=]\s*(?:(?:bearer|basic)\s+[\w+/=.~:-]+|"[^"]*"|'[^']*'|[^\s,;}]+)"""
)
_MAX_ITEMS = 128
_MAX_DEPTH = 8
_MAX_STRING = 2048
_MAX_NODES = 512


class Processor:
    def __init__(self, api_key, max_field_bytes, field_processor):
        self.api_key = api_key
        self.max_field_bytes = max_field_bytes
        self.field_processor = field_processor

    def field(self, name, value, *, object_only=False):
        clean = self.normalize(value)
        if self.field_processor is not None:
            # Give callbacks bounded, already redacted JSON and recheck what comes back.
            try:
                clean = self.normalize(self.field_processor(name, clean))
            except (Exception, CancelledError):
                clean = self.normalize(value)
        if object_only and not isinstance(clean, dict):
            clean = {_MARKER: "unsupported"}
        return clean

    def normalize(self, value):
        try:
            clean = _Normalizer(self.api_key).convert(value)
            if len(encode(clean)) <= self.max_field_bytes:
                return clean
        except (Exception, CancelledError):
            return {_MARKER: "unsupported"}
        return {_MARKER: "truncated"}


class _Normalizer:
    def __init__(self, api_key):
        self.api_key = api_key
        self.active = set()
        self.remaining = _MAX_NODES

    def text(self, value):
        value = str.encode(value, "utf-8", errors="replace").decode("utf-8")
        if self.api_key:
            value = value.replace(self.api_key, _REDACTED)
        return _SENSITIVE_TEXT.sub(_REDACTED, value)

    def convert(self, value, depth=0):
        if self.remaining <= 0 or depth > _MAX_DEPTH:
            return {_MARKER: "truncated"}
        self.remaining -= 1
        if value is None or type(value) is bool:
            return value
        if type(value) is int:
            return value if value.bit_length() <= 14000 else {_MARKER: "truncated"}
        if type(value) is float:
            return value if math.isfinite(value) else {_MARKER: "unsupported"}
        if isinstance(value, str):
            if len(value) > MAX_FIELD_BYTES:
                return {_MARKER: "truncated"}
            clean = self.text(value)
            if len(clean) <= _MAX_STRING:
                return clean
            return {_MARKER: "truncated", "prefix": clean[:_MAX_STRING]}
        if not isinstance(value, (dict, list, tuple)):
            return {_MARKER: "unsupported"}
        identity = id(value)
        if identity in self.active:
            return {_MARKER: "cycle"}
        self.active.add(identity)
        try:
            if isinstance(value, dict):
                return self.mapping(value, depth)
            return self.sequence(value, depth)
        finally:
            self.active.remove(identity)

    def mapping(self, value, depth):
        result = {}
        for index, (key, child) in enumerate(islice(dict.items(value), _MAX_ITEMS + 1)):
            if index == _MAX_ITEMS or self.remaining <= 0:
                result[_MARKER] = "truncated"
                break
            if not isinstance(key, str) or len(key) > _MAX_STRING:
                result[_MARKER] = "truncated"
                continue
            normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
            if self.api_key and self.api_key in key:
                result[_REDACTED] = _REDACTED
                continue
            clean_key = self.text(key)
            result[clean_key] = (_REDACTED if _SENSITIVE_KEY.search(normalized)
                                 else self.convert(child, depth + 1))
        return result

    def sequence(self, value, depth):
        result = []
        items = list.__iter__(value) if isinstance(value, list) else tuple.__iter__(value)
        for index, child in enumerate(islice(items, _MAX_ITEMS + 1)):
            if index == _MAX_ITEMS or self.remaining <= 0:
                result.append({_MARKER: "truncated"})
                break
            result.append(self.convert(child, depth + 1))
        return result
