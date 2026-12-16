"""Build small OTLP/JSON exports for tests, encoded the way the Collector file exporter does."""

import json
from collections.abc import Mapping, Sequence
from typing import Any, cast

type Attrs = Mapping[str, object]

CLIENT, INTERNAL = 3, 1
UNSET, ERROR = 0, 2
CUMULATIVE, DELTA = 2, 1


def any_value(value: object) -> dict[str, Any]:
    match value:
        case bool():
            return {"boolValue": value}
        case int():
            return {"intValue": str(value)}
        case float():
            return {"doubleValue": value}
        case str():
            return {"stringValue": value}
        case list() | tuple():
            items = cast(Sequence[object], value)
            return {"arrayValue": {"values": [any_value(v) for v in items]}}
        case _:
            raise TypeError(value)


def attributes(attrs: Attrs) -> list[dict[str, Any]]:
    return [{"key": k, "value": any_value(v)} for k, v in attrs.items()]


TRACE_ID = "5b8efff798038103d269b633813fc60c"
START = 1796634001000000000


def span(
    name: str,
    attrs: Attrs,
    *,
    kind: int = CLIENT,
    status: int = UNSET,
    trace_id: str = TRACE_ID,
    span_id: str = "eee19b7ec3c1b174",
    parent: str | None = None,
    start: int = 0,
    end: int = 120_000_000,
) -> dict[str, Any]:
    """A span; ``start`` and ``end`` are nanoseconds after a fixed moment."""
    built: dict[str, Any] = {
        "traceId": trace_id,
        "spanId": span_id,
        "name": name,
        "kind": kind,
        "startTimeUnixNano": str(START + start),
        "endTimeUnixNano": str(START + end),
        "attributes": attributes(attrs),
        "status": {"code": status} if status else {},
    }
    if parent is not None:
        built["parentSpanId"] = parent
    return built


def traces(*spans: dict[str, Any]) -> bytes:
    """One export request per span, as JSON lines."""
    lines = [
        json.dumps(
            {
                "resourceSpans": [
                    {
                        "resource": {"attributes": attributes({"service.name": "subject"})},
                        "scopeSpans": [{"scope": {"name": "test"}, "spans": [s]}],
                    }
                ]
            }
        )
        for s in spans
    ]
    return ("\n".join(lines) + "\n").encode() if lines else b""


def traces_from(
    *spans: dict[str, Any],
    service: str | None = "canitrace-driver",
    scope: str = "test",
    resource: Attrs | None = None,
) -> bytes:
    """One export request with all spans under one resource and scope, as one JSON line."""
    attrs: dict[str, object] = {} if service is None else {"service.name": service}
    attrs |= resource or {}
    request = {
        "resourceSpans": [
            {
                "resource": {"attributes": attributes(attrs)},
                "scopeSpans": [{"scope": {"name": scope}, "spans": list(spans)}],
            }
        ]
    }
    return (json.dumps(request) + "\n").encode()


def counter(
    name: str, unit: str, points: Sequence[tuple[Attrs, int]], *, time: int = 1796634002000000000
) -> dict[str, Any]:
    """A monotonic cumulative sum; `points` are (attributes, value)."""
    return {
        "name": name,
        "unit": unit,
        "sum": {
            "aggregationTemporality": CUMULATIVE,
            "isMonotonic": True,
            "dataPoints": [
                {"attributes": attributes(a), "timeUnixNano": str(time), "asInt": str(value)}
                for a, value in points
            ],
        },
    }


def metrics_from_scopes(*scopes: tuple[str, Sequence[dict[str, Any]]]) -> bytes:
    """One export request with one scope per (scope name, metrics), as one JSON line."""
    request = {
        "resourceMetrics": [
            {
                "resource": {"attributes": attributes({"service.name": "canitrace-driver"})},
                "scopeMetrics": [{"scope": {"name": n}, "metrics": list(m)} for n, m in scopes],
            }
        ]
    }
    return (json.dumps(request) + "\n").encode()


def histogram(
    name: str,
    unit: str,
    points: Sequence[tuple[Attrs, int, float]],
    *,
    temporality: int = CUMULATIVE,
    time: int = 1796634002000000000,
) -> dict[str, Any]:
    """`points` are (attributes, count, sum)."""
    return {
        "name": name,
        "unit": unit,
        "histogram": {
            "aggregationTemporality": temporality,
            "dataPoints": [
                {
                    "attributes": attributes(a),
                    "timeUnixNano": str(time),
                    "count": str(count),
                    "sum": total,
                }
                for a, count, total in points
            ],
        },
    }


def metrics(*exports: Sequence[dict[str, Any]]) -> bytes:
    """One export request per sequence of metrics, as JSON lines."""
    lines = [
        json.dumps(
            {
                "resourceMetrics": [
                    {
                        "resource": {"attributes": attributes({"service.name": "subject"})},
                        "scopeMetrics": [{"scope": {"name": "test"}, "metrics": list(m)}],
                    }
                ]
            }
        )
        for m in exports
    ]
    return ("\n".join(lines) + "\n").encode() if lines else b""
