"""Structural parsing of Socket.IO WebSocket frames (Sisense pivot2 query transport).

Sisense pivot2 widgets query over Socket.IO (WebSocket transport, path ``/gateway``,
namespace ``/pivot2``): the client emits ``pivot`` with a JSON string
``{queryGuid, ...widget JAQL}`` and the server answers with events named
``<type>-<queryGuid>`` (headers, metadata, data, grand, finish, error, ...).

Only structure is extracted: direction, size, Engine.IO/Socket.IO packet types,
namespace, event category, ack id, and a masked correlation id. Frame text is
never stored. The ``csrf`` event (its payload carries the XSRF token) and
connect/open packets (they carry session ids) are classified without parsing
their bodies. Category labels come from a fixed allowlist (``SAFE_CATEGORIES``);
security events are labelled ``security_handshake`` and any other event name
``event:other``, so no label is derived from frame content.

Response envelopes are recognised only inside the ``/pivot2`` namespace:
``<type>-<correlation id>`` event names (the id is opaque: the dashboard may
supply its own ``queryGuid`` instead of a UUID), the same name wrapped as a
``{"eventName": ...}`` JSON string, Socket.IO binary events (attachment count
only; attachment bytes are never decoded), and generic events whose payload
carries a known type key and correlation key. Only those known keys are read. The parsed pivot query (a client-sent JAQL) is returned to the
caller for in-memory evaluation only, like observed REST JAQL request bodies.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping

from ede.sanitize import SensitiveOutputError, is_secret_key

ENGINE_TYPES = {"0": "open", "1": "close", "2": "ping", "3": "pong", "4": "message", "5": "upgrade", "6": "noop"}
SOCKET_TYPES = {"0": "connect", "1": "disconnect", "2": "event", "3": "ack", "4": "connect_error",
                "5": "binary_event", "6": "binary_ack"}
PIVOT_MESSAGE_TYPES = frozenset({"headers", "metadata", "data", "grand", "finish", "error", "totalRows",
                                 "dataFinish", "dataBars", "rangeMinMax"})
PIVOT_QUERY_EVENT = "pivot"
NEVER_PARSED_EVENTS = frozenset({"csrf", "authenticate", "auth", "token", "login"})
SECURITY_HANDSHAKE = "security_handshake"
KNOWN_EVENTS = frozenset({"listen", "register", "_registerEvent", "connect", "disconnect", "error",
                          "queryStart", "queryEnd", "queryError"})
OTHER_EVENT = "event:other"
PIVOT_NAMESPACE = "/pivot2"
ROOT_NAMESPACE = "/"
SAFE_CATEGORIES = frozenset(
    {f"engineio_{name}" for name in ENGINE_TYPES.values() if name != "message"}
    | {f"socketio_{name}" for name in ("connect", "disconnect", "connect_error", "binary_event", "binary_ack",
                                       "ack", "unknown", "unparseable", "event_without_name")}
    | {"binary", "text_other", "pivot_query", SECURITY_HANDSHAKE, OTHER_EVENT}
    | {f"pivot_{name}" for name in PIVOT_MESSAGE_TYPES}
    | {f"event:{name}" for name in KNOWN_EVENTS}
)
ENVELOPES = frozenset({"event_name", "json_event_name", "payload_typed"})
CORRELATION_FORMATS = frozenset({"uuid", "opaque"})
CORRELATION_KEYS = ("queryGuid", "queryGUID", "guid", "queryId", "requestId", "subType")
TYPE_KEYS = ("type", "messageType", "mType", "eventType")
FRAME_KEYS = frozenset({"direction", "kind", "size", "category", "engine", "socket", "namespace", "ack_id", "guid",
                        "t_ms", "path", "envelope", "correlation_format", "binary_attachments"})
DIRECTIONS = ("sent", "received")
MAX_SHAPE_DEPTH = 4
MAX_SHAPE_KEYS = 25

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_RESPONSE_NAME = re.compile(r"^([A-Za-z]{1,30})-([A-Za-z0-9][A-Za-z0-9_.:-]{3,127})$")
_CORRELATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{3,127}$")
_MASKED = re.compile(r"^id-[0-9a-f]{10}$")
# Protocol-style key names only (lowercase camelCase); objects keyed by data members
# (partner/issuer names, numbers) are counted as unlisted keys, never named.
_SAFE_KEY = re.compile(r"^[a-z_][A-Za-z0-9_]{0,29}$")
_NAMESPACE = re.compile(r"^/[A-Za-z0-9_-]{1,40}$")


def mask(value: Any) -> str:
    """Stable, non-reversible correlation id for a protocol identifier."""
    return "id-" + hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:10]


def _correlation(raw: str) -> tuple[str, str]:
    return mask(raw.lower()), "uuid" if _UUID.fullmatch(raw) else "opaque"


def _event_category(name: Any, in_scope: bool = True, envelope: str = "event_name") -> tuple[str, dict[str, Any]]:
    """(allowlisted category, extra structural info). Unknown names are never echoed."""
    if not isinstance(name, str):
        return OTHER_EVENT, {}
    if name.lower() in NEVER_PARSED_EVENTS:
        return SECURITY_HANDSHAKE, {}
    if name.startswith("{"):
        if envelope != "event_name":
            return OTHER_EVENT, {}
        try:
            inner = json.loads(name).get("eventName")
        except (ValueError, AttributeError):
            return OTHER_EVENT, {}
        return _event_category(inner, in_scope, "json_event_name")
    if name == PIVOT_QUERY_EVENT:
        return "pivot_query", {}
    match = _RESPONSE_NAME.match(name) if in_scope else None
    if match:
        guid, fmt = _correlation(match.group(2))
        known = match.group(1) in PIVOT_MESSAGE_TYPES
        # An unknown type keeps the generic label; only its masked id is kept, for correlation counts.
        return (f"pivot_{match.group(1)}" if known else OTHER_EVENT), {"guid": guid, "correlation_format": fmt,
                                                                        "envelope": envelope}
    return (f"event:{name}" if name in KNOWN_EVENTS else OTHER_EVENT), {}


def _typed_payload(argument: Any) -> tuple[str, dict[str, Any], Any] | None:
    """A generic event whose payload names a known message type and a correlation id (known keys only)."""
    payload = _json_object(argument)
    if payload is None:
        return None
    kind = next((payload[k] for k in TYPE_KEYS if isinstance(payload.get(k), str)), None)
    raw = next((payload[k] for k in CORRELATION_KEYS if isinstance(payload.get(k), str)), None)
    if kind not in PIVOT_MESSAGE_TYPES or raw is None or not _CORRELATION_ID.match(raw):
        return None
    guid, fmt = _correlation(raw)
    body = payload.get("data", payload.get("payload"))
    return f"pivot_{kind}", {"guid": guid, "correlation_format": fmt, "envelope": "payload_typed"}, body


def parse_frame(payload: Any, direction: str) -> tuple[dict[str, Any], Any]:
    """Return (structural info, event argument kept only for in-memory use by the caller)."""
    info: dict[str, Any] = {"direction": direction}
    if isinstance(payload, (bytes, bytearray, memoryview)):
        info.update(kind="binary", size=len(payload), category="binary")
        return info, None
    text = payload if isinstance(payload, str) else ""
    info.update(kind="text", size=len(text.encode("utf-8", "ignore")))
    if not text or text[0] not in ENGINE_TYPES:
        info["category"] = "text_other"
        return info, None
    info["engine"] = ENGINE_TYPES[text[0]]
    if text[0] != "4":
        info["category"] = f"engineio_{info['engine']}"
        return info, None
    rest = text[1:]
    if not rest or rest[0] not in SOCKET_TYPES:
        info["category"] = "socketio_unknown"
        return info, None
    info["socket"] = SOCKET_TYPES[rest[0]]
    rest = rest[1:]
    binary = info["socket"] in ("binary_event", "binary_ack")
    attachments = re.match(r"(\d{1,4})-", rest) if binary else None
    if attachments:
        info["binary_attachments"] = int(attachments.group(1))
        rest = rest[attachments.end():]
    if rest.startswith("/"):
        namespace, _, rest = rest.partition(",")
        info["namespace"] = namespace if _NAMESPACE.match(namespace) else "{namespace}"
    if info["socket"] in ("connect", "disconnect", "connect_error"):
        info["category"] = f"socketio_{info['socket']}"
        return info, None
    ack = re.match(r"\d{1,9}", rest)
    if ack:
        info["ack_id"] = int(ack.group(0))
        rest = rest[ack.end():]
    if info["socket"] == "binary_ack":
        info["category"] = "socketio_binary_ack"
        return info, None
    try:
        args = json.loads(rest) if rest else None
    except ValueError:
        info["category"] = "socketio_unparseable"
        return info, None
    if info["socket"] == "ack":
        info["category"] = "socketio_ack"
        return info, None
    if not isinstance(args, list) or not args:
        info["category"] = "socketio_binary_event" if binary else "socketio_event_without_name"
        return info, None
    in_scope = info.get("namespace") == PIVOT_NAMESPACE
    category, extra = _event_category(args[0], in_scope)
    info["category"] = category
    if category == SECURITY_HANDSHAKE:
        return info, None
    argument = args[1] if len(args) > 1 else None
    if category == "pivot_query":
        query = _json_object(argument)
        if query is None:
            return info, None
        if "queryGuid" in query:
            info["guid"], info["correlation_format"] = _correlation(str(query.pop("queryGuid")))
        return info, query
    if category == OTHER_EVENT and in_scope and not extra:
        typed = _typed_payload(argument)
        if typed is not None:
            info["category"], extra, argument = typed
    if extra.get("guid"):
        info.update(extra)
        return info, argument
    return info, None


def _json_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return dict(value) if isinstance(value, dict) else None


def shape(value: Any, depth: int = 0) -> Any:
    """Type structure of a decoded message: key names (safe ones only), types, and array lengths. No values."""
    if isinstance(value, str) and depth == 0:
        try:
            value = json.loads(value)
        except ValueError:
            return "string"
    if isinstance(value, bool):
        return "boolean"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        out: dict[str, Any] = {"type": "array", "length": len(value)}
        if value and depth < MAX_SHAPE_DEPTH:
            out["first_item"] = shape(value[0], depth + 1)
        return out
    if isinstance(value, dict):
        keys = [k for k in value if isinstance(k, str) and _SAFE_KEY.match(k) and not is_secret_key(k)]
        out = {"type": "object", "key_count": len(value), "unlisted_keys": len(value) - min(len(keys), MAX_SHAPE_KEYS)}
        if depth < MAX_SHAPE_DEPTH:
            out["keys"] = {k: shape(value[k], depth + 1) for k in keys[:MAX_SHAPE_KEYS]}
        return out
    return type(value).__name__


def _count(value: Any, path: str) -> None:
    if type(value) is not int or value < 0:
        raise SensitiveOutputError(f"WebSocket diagnostic count at {path} is not a non-negative integer")


def _label(label: Any, where: str) -> None:
    direction, _, category = str(label).partition(":")
    if direction not in DIRECTIONS or category not in SAFE_CATEGORIES:
        raise SensitiveOutputError(f"WebSocket category label not in allowlist at {where}")


def _namespace(namespace: Any, where: str) -> None:
    if not (namespace in ("{namespace}", ROOT_NAMESPACE) or (isinstance(namespace, str) and _NAMESPACE.match(namespace))):
        raise SensitiveOutputError(f"WebSocket namespace label not allowed at {where}")


def validate_network_diagnostics(network: Any, path: str = "$.traffic.network") -> None:
    """Fail closed unless WebSocket diagnostics hold only allowlisted labels and integer counts."""
    if not isinstance(network, Mapping):
        return
    for index, websocket in enumerate(network.get("websockets") or []):
        where = f"{path}.websockets[{index}]"
        if not isinstance(websocket, Mapping):
            raise SensitiveOutputError(f"Unexpected WebSocket diagnostic structure at {where}")
        categories = websocket.get("categories", {})
        namespaces = websocket.get("namespaces", {})
        if not isinstance(categories, Mapping) or not isinstance(namespaces, Mapping):
            raise SensitiveOutputError(f"Unexpected WebSocket category structure at {where}")
        for label, count in categories.items():
            _label(label, f"{where}.categories")
            _count(count, f"{where}.categories")
        for namespace, count in namespaces.items():
            _namespace(namespace, f"{where}.namespaces")
            _count(count, f"{where}.namespaces")
        by_namespace = websocket.get("namespace_categories", {})
        if not isinstance(by_namespace, Mapping):
            raise SensitiveOutputError(f"Unexpected WebSocket category structure at {where}")
        for namespace, counts in by_namespace.items():
            _namespace(namespace, f"{where}.namespace_categories")
            if not isinstance(counts, Mapping):
                raise SensitiveOutputError(f"Unexpected WebSocket category structure at {where}")
            for label, count in counts.items():
                _label(label, f"{where}.namespace_categories")
                _count(count, f"{where}.namespace_categories")
    for index, frame in enumerate(network.get("websocket_frame_timeline") or []):
        where = f"{path}.websocket_frame_timeline[{index}]"
        if (not isinstance(frame, Mapping) or frame.get("category") not in SAFE_CATEGORIES
                or frame.get("direction") not in DIRECTIONS or not set(frame) <= FRAME_KEYS
                or frame.get("envelope", "event_name") not in ENVELOPES
                or frame.get("correlation_format", "uuid") not in CORRELATION_FORMATS
                or ("guid" in frame and not (isinstance(frame["guid"], str) and _MASKED.match(frame["guid"])))):
            raise SensitiveOutputError(f"WebSocket frame record not in allowlist at {where}")
