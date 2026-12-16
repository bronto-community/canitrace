"""Read OTLP/JSON trace and metric exports into a flat view for scoring (ADR-0010).

Raw OTLP is the evidence; this module derives a view from it and never changes it. It accepts a
single export request or JSON lines with one export request per line, which is what the
OpenTelemetry Collector file exporter writes. Anything it cannot read raises OtlpError, which the
scorer reports as an `error` outcome rather than as missing telemetry.
"""

import dataclasses
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, cast

type Value = str | int | float | bool | tuple["Value", ...] | Mapping[str, "Value"] | None

_SPAN_KINDS = ("UNSPECIFIED", "INTERNAL", "SERVER", "CLIENT", "PRODUCER", "CONSUMER")
_STATUS_CODES = ("UNSET", "OK", "ERROR")
_TEMPORALITIES = ("UNSPECIFIED", "DELTA", "CUMULATIVE")


class OtlpError(ValueError):
    """The input is not a readable OTLP/JSON export."""


def _no_attributes() -> Mapping[str, Value]:
    return {}


@dataclass(frozen=True)
class Span:
    """One span. The fields after ``attributes`` place it: its trace, its parent, when it ran,
    and the instrumentation scope and resource it was exported under (rubric v2, ADR-0031,
    ADR-0033). ``parent_span_id`` is empty for a root span; times are Unix nanoseconds."""

    name: str
    kind: str
    status: str
    attributes: Mapping[str, Value]
    trace_id: str = ""
    span_id: str = ""
    parent_span_id: str = ""
    start: int = 0
    end: int = 0
    scope: str = ""
    resource: Mapping[str, Value] = dataclasses.field(default_factory=_no_attributes)


@dataclass(frozen=True)
class Point:
    """One data point of one metric. `count` and `sum` are set for histograms only.

    `temporality` is delta, cumulative or unspecified; `time` is the point's timeUnixNano.
    """

    metric: str
    instrument: str
    unit: str
    temporality: str
    time: int
    attributes: Mapping[str, Value]
    count: int | None
    sum: int | float | None
    value: int | float | None
    scope: str = ""
    resource: Mapping[str, Value] = dataclasses.field(default_factory=_no_attributes)


def _requests(data: bytes, top_key: str) -> Iterator[dict[str, Any]]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise OtlpError("not UTF-8") from error
    stripped = text.strip()
    if not stripped:
        return
    try:
        docs: list[object] = [json.loads(stripped)]
    except json.JSONDecodeError:
        try:
            docs = [json.loads(line) for line in stripped.splitlines() if line.strip()]
        except json.JSONDecodeError as error:
            raise OtlpError(f"not JSON or JSON lines (line {error.lineno})") from error
    for doc in docs:
        if not isinstance(doc, dict) or top_key not in doc:
            raise OtlpError(f"expected an object with {top_key}")
        yield cast(dict[str, Any], doc)


def _list(parent: Mapping[str, Any], *keys: str) -> list[Any]:
    for key in keys:
        if key in parent:
            value = parent[key]
            if not isinstance(value, list):
                raise OtlpError(f"{key} is not a list")
            return cast(list[Any], value)
    return []


def _int(raw: object, what: str) -> int:
    # Protobuf JSON encodes 64-bit integers as strings.
    if isinstance(raw, bool):
        raise OtlpError(f"{what} is not an integer")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            pass
    raise OtlpError(f"{what} is not an integer")


def _number(raw: object, what: str) -> int | float:
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        try:
            return float(raw)
        except ValueError:
            pass
    raise OtlpError(f"{what} is not a number")


def _any_value(raw: object) -> Value:
    if not isinstance(raw, dict):
        raise OtlpError("attribute value is not an object")
    value = cast(dict[str, Any], raw)
    if not value:
        return None
    if len(value) != 1:
        raise OtlpError("attribute value has more than one field")
    ((field, item),) = value.items()
    match field:
        case "stringValue" if isinstance(item, str):
            return item
        case "boolValue" if isinstance(item, bool):
            return item
        case "intValue":
            return _int(item, "intValue")
        case "doubleValue":
            return float(_number(item, "doubleValue"))
        case "arrayValue" if isinstance(item, dict):
            return tuple(_any_value(v) for v in _list(cast(dict[str, Any], item), "values"))
        case "kvlistValue" if isinstance(item, dict):
            return _attributes(_list(cast(dict[str, Any], item), "values"))
        case "bytesValue" if isinstance(item, str):
            return item
        case _:
            raise OtlpError(f"unsupported attribute value {field}")


def _attributes(raw: list[Any]) -> dict[str, Value]:
    result: dict[str, Value] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            raise OtlpError("attribute is not an object")
        kv = cast(dict[str, Any], entry)
        if not isinstance(kv.get("key"), str):
            raise OtlpError("attribute without a string key")
        result[kv["key"]] = _any_value(kv.get("value", {}))
    return result


def _enum(raw: object, names: tuple[str, ...], prefix: str, what: str) -> str:
    if raw is None:
        return names[0]
    if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw < len(names):
        return names[raw]
    if isinstance(raw, str) and raw.startswith(prefix) and raw[len(prefix) :] in names:
        return raw[len(prefix) :]
    raise OtlpError(f"unknown {what} {raw!r}")


def read_spans(data: bytes) -> tuple[Span, ...]:
    """Every span in an OTLP/JSON trace export, in file order."""
    spans: list[Span] = []
    for request in _requests(data, "resourceSpans"):
        for resource in _list(request, "resourceSpans"):
            resource_attributes = _resource_attributes(resource)
            for scope in _list(resource, "scopeSpans", "instrumentationLibrarySpans"):
                scope_name = _scope_name(scope)
                for raw in _list(scope, "spans"):
                    if not isinstance(raw, dict):
                        raise OtlpError("span is not an object")
                    span = cast(dict[str, Any], raw)
                    status = cast(dict[str, Any], span.get("status") or {})
                    spans.append(
                        Span(
                            name=str(span.get("name", "")),
                            kind=_enum(span.get("kind"), _SPAN_KINDS, "SPAN_KIND_", "span kind"),
                            status=_enum(
                                status.get("code"), _STATUS_CODES, "STATUS_CODE_", "status code"
                            ),
                            attributes=_attributes(_list(span, "attributes")),
                            trace_id=_id(span.get("traceId"), "traceId"),
                            span_id=_id(span.get("spanId"), "spanId"),
                            parent_span_id=_id(span.get("parentSpanId"), "parentSpanId"),
                            start=_int(span.get("startTimeUnixNano", 0), "startTimeUnixNano"),
                            end=_int(span.get("endTimeUnixNano", 0), "endTimeUnixNano"),
                            scope=scope_name,
                            resource=resource_attributes,
                        )
                    )
    return tuple(spans)


def _id(raw: object, what: str) -> str:
    """A trace or span id as OTLP/JSON writes it: hex, or empty when absent."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise OtlpError(f"{what} is not a string")
    return raw.lower()


def _resource_attributes(resource: Mapping[str, Any]) -> dict[str, Value]:
    raw: object = resource.get("resource") or {}
    if not isinstance(raw, dict):
        raise OtlpError("resource is not an object")
    return _attributes(_list(cast(dict[str, Any], raw), "attributes"))


def _scope_name(scope: Mapping[str, Any]) -> str:
    raw: object = scope.get("scope", scope.get("instrumentationLibrary")) or {}
    if not isinstance(raw, dict):
        raise OtlpError("scope is not an object")
    name = cast(dict[str, Any], raw).get("name", "")
    return name if isinstance(name, str) else ""


def read_points(data: bytes) -> tuple[Point, ...]:
    """Every data point in an OTLP/JSON metric export, in file order."""
    points: list[Point] = []
    for request in _requests(data, "resourceMetrics"):
        for resource in _list(request, "resourceMetrics"):
            resource_attributes = _resource_attributes(resource)
            for scope in _list(resource, "scopeMetrics", "instrumentationLibraryMetrics"):
                scope_name = _scope_name(scope)
                for raw in _list(scope, "metrics"):
                    if not isinstance(raw, dict):
                        raise OtlpError("metric is not an object")
                    points.extend(
                        dataclasses.replace(p, scope=scope_name, resource=resource_attributes)
                        for p in _metric_points(cast(dict[str, Any], raw))
                    )
    return tuple(points)


def _metric_points(metric: dict[str, Any]) -> Iterator[Point]:
    name = metric.get("name")
    if not isinstance(name, str):
        raise OtlpError("metric without a name")
    unit = str(metric.get("unit", ""))
    for instrument in ("histogram", "exponentialHistogram", "sum", "gauge"):
        if instrument not in metric:
            continue
        body = metric[instrument]
        if not isinstance(body, dict):
            raise OtlpError(f"{name}: {instrument} is not an object")
        kind = "histogram" if instrument == "exponentialHistogram" else instrument
        temporality = _enum(
            cast(dict[str, Any], body).get("aggregationTemporality"),
            _TEMPORALITIES,
            "AGGREGATION_TEMPORALITY_",
            "aggregation temporality",
        ).lower()
        for raw in _list(cast(dict[str, Any], body), "dataPoints"):
            if not isinstance(raw, dict):
                raise OtlpError(f"{name}: data point is not an object")
            point = cast(dict[str, Any], raw)
            attributes = _attributes(_list(point, "attributes"))
            time = _int(point.get("timeUnixNano", 0), f"{name}: timeUnixNano")
            if kind == "histogram":
                total = point.get("sum")
                yield Point(
                    metric=name,
                    instrument=kind,
                    unit=unit,
                    temporality=temporality,
                    time=time,
                    attributes=attributes,
                    count=_int(point.get("count", 0), f"{name}: count"),
                    sum=None if total is None else _number(total, f"{name}: sum"),
                    value=None,
                )
            else:
                raw_value = point.get("asInt", point.get("asDouble"))
                value = (
                    _int(raw_value, f"{name}: asInt")
                    if "asInt" in point
                    else None
                    if raw_value is None
                    else _number(raw_value, f"{name}: asDouble")
                )
                yield Point(name, kind, unit, temporality, time, attributes, None, None, value)
        return
    raise OtlpError(f"{name}: unsupported metric type")
