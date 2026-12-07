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


def span(name: str, attrs: Attrs, *, kind: int = CLIENT, status: int = UNSET) -> dict[str, Any]:
    return {
        "traceId": "5b8efff798038103d269b633813fc60c",
        "spanId": "eee19b7ec3c1b174",
        "name": name,
        "kind": kind,
        "startTimeUnixNano": "1796634001000000000",
        "endTimeUnixNano": "1796634001120000000",
        "attributes": attributes(attrs),
        "status": {"code": status} if status else {},
    }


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
