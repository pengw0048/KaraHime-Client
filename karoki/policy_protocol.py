"""Versioned, bounded policy wire format shared by clients and the service."""

from __future__ import annotations

import json
import math

PROTOCOL_VERSION = 1
POLICY_VERSION = "shared-v1"
MAX_REQUEST_BYTES = 2 * 1024 * 1024
PROVIDERS = ("youtube", "bilibili", "youtube_music")
OPERATIONS = frozenset({"query_plan", "lyric_search_plan"})

def _bounded_json(value) -> None:
    nodes = 0

    def visit(item, depth=0):
        nonlocal nodes
        nodes += 1
        if nodes > 100_000 or depth > 24:
            raise ValueError("Policy payload is too complex")
        if item is None or type(item) in (str, bool, int):
            return
        if type(item) is float and math.isfinite(item):
            return
        if isinstance(item, list):
            for child in item:
                visit(child, depth + 1)
            return
        if isinstance(item, dict) and all(isinstance(key, str) for key in item):
            for child in item.values():
                visit(child, depth + 1)
            return
        raise ValueError("Policy payload must contain finite JSON values")

    visit(value)
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_REQUEST_BYTES:
        raise ValueError("Policy payload exceeds the 2 MiB limit")


def _query(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise ValueError("Search query must contain between 1 and 1000 characters")
    return value


def _kind(value) -> str:
    if value not in ("song", "instrumental"):
        raise ValueError("Unknown search kind")
    return value


def _providers(value) -> list[str]:
    if (not isinstance(value, list) or not value or len(value) > len(PROVIDERS)
            or any(not isinstance(item, str) or item not in PROVIDERS for item in value)
            or len(set(value)) != len(value)):
        raise ValueError("Invalid search providers")
    return value


def validate_payload(operation: str, payload: dict) -> None:
    """Validate the public operation boundary before invoking existing logic."""
    if operation not in OPERATIONS:
        raise ValueError("Unknown policy operation")
    if not isinstance(payload, dict):
        raise ValueError("Policy payload must be an object")
    _bounded_json(payload)
    fields = {
        "query_plan": ({"query", "providers"}, {"kind"}),
        "lyric_search_plan": ({"sources"}, set()),
    }
    required, optional = fields[operation]
    if not required <= payload.keys() or payload.keys() - required - optional:
        raise ValueError("Unexpected or missing policy fields")
    if operation == "query_plan":
        _query(payload["query"])
        _kind(payload.get("kind", "song"))
        _providers(payload["providers"])
    elif operation == "lyric_search_plan":
        from karoki.lyric_search_contract import validate_sources
        validate_sources(payload["sources"])
