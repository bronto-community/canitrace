import json

import pytest

from canitrace.otlp import OtlpError, read_points, read_spans
from tests import otlp_build as b


def test_reads_spans_from_json_lines() -> None:
    data = b.traces(
        b.span("chat m", {"a": "x", "n": 23, "f": 0.5, "ok": True, "l": ["stop"]}),
        b.span("other", {}, kind=b.INTERNAL, status=b.ERROR),
    )
    first, second = read_spans(data)
    assert first.name == "chat m"
    assert first.kind == "CLIENT"
    assert first.status == "UNSET"
    assert dict(first.attributes) == {"a": "x", "n": 23, "f": 0.5, "ok": True, "l": ("stop",)}
    assert (second.kind, second.status) == ("INTERNAL", "ERROR")


def test_reads_a_single_export_request_and_enum_names() -> None:
    request = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "s",
                                "kind": "SPAN_KIND_CLIENT",
                                "status": {"code": "STATUS_CODE_ERROR"},
                                "attributes": [{"key": "n", "value": {"intValue": 7}}],
                            }
                        ]
                    }
                ]
            }
        ]
    }
    (span,) = read_spans(json.dumps(request, indent=2).encode())
    assert (span.kind, span.status, span.attributes["n"]) == ("CLIENT", "ERROR", 7)


def test_spans_carry_their_place_scope_and_resource() -> None:
    """Rubric v2 matches spans to turns by time, builds the agent tree from parents and reads
    the resource and scope (ADR-0031, ADR-0033)."""
    root = b.span("invoke_agent a", {}, span_id="A1B2C3D4E5F60718", kind=b.INTERNAL)
    child = b.span("chat m", {}, span_id="0000000000000002", parent="a1b2c3d4e5f60718", start=5)
    data = b.traces_from(root, child, scope="instr", resource={"host.name": "h"})
    first, second = read_spans(data)
    assert (first.trace_id, first.span_id, first.parent_span_id) == (
        b.TRACE_ID,
        "a1b2c3d4e5f60718",
        "",
    )
    assert second.parent_span_id == first.span_id
    assert (second.start, second.end) == (b.START + 5, b.START + 120_000_000)
    assert second.scope == "instr"
    assert dict(second.resource) == {"service.name": "canitrace-driver", "host.name": "h"}


def test_spans_without_scope_or_resource() -> None:
    request = {"resourceSpans": [{"scopeSpans": [{"spans": [{"name": "s"}]}]}]}
    (span,) = read_spans(json.dumps(request).encode())
    assert (span.scope, dict(span.resource), span.trace_id, span.start) == ("", {}, "", 0)


@pytest.mark.parametrize(
    "data",
    [
        b'{"resourceSpans": [{"resource": [1], "scopeSpans": []}]}',
        b'{"resourceSpans": [{"scopeSpans": [{"scope": "x", "spans": []}]}]}',
        b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"traceId": 7}]}]}]}',
    ],
)
def test_unreadable_places_raise(data: bytes) -> None:
    with pytest.raises(OtlpError):
        read_spans(data)


def test_points_carry_scope_and_resource() -> None:
    data = b.metrics_from_scopes(("one", [b.counter("m", "1", [({}, 3)])]))
    (point,) = read_points(data)
    assert (point.scope, point.resource["service.name"], point.value) == (
        "one",
        "canitrace-driver",
        3,
    )


def test_empty_export_has_no_spans() -> None:
    assert read_spans(b"") == ()
    assert read_spans(b"\n") == ()


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b"\xff",
        b"[]",
        b'{"resourceMetrics": []}',
        b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"kind": 9}]}]}]}',
        b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"attributes": [{"key": "k"'
        b', "value": {"intValue": "x"}}]}]}]}]}',
        b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"attributes": [{"value": {}}]}]}]}]}',
        b'{"resourceSpans": {"not": "a list"}}',
    ],
)
def test_unreadable_traces_raise(data: bytes) -> None:
    with pytest.raises(OtlpError):
        read_spans(data)


def test_reads_histogram_points() -> None:
    data = b.metrics(
        [b.histogram("gen_ai.client.token.usage", "{token}", [({"t": "input"}, 1, 23.0)])]
    )
    (point,) = read_points(data)
    assert point.metric == "gen_ai.client.token.usage"
    assert (point.instrument, point.unit, point.temporality) == (
        "histogram",
        "{token}",
        "cumulative",
    )
    assert (point.count, point.sum, point.value) == (1, 23.0, None)
    assert dict(point.attributes) == {"t": "input"}


def test_reads_sum_points() -> None:
    metric = {
        "name": "calls",
        "sum": {
            "aggregationTemporality": 1,
            "isMonotonic": True,
            "dataPoints": [{"asInt": "3", "timeUnixNano": "5"}],
        },
    }
    (point,) = read_points(
        json.dumps({"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}).encode()
    )
    assert (point.instrument, point.temporality, point.value, point.time) == ("sum", "delta", 3, 5)


def test_unsupported_metric_type_raises() -> None:
    data = json.dumps(
        {"resourceMetrics": [{"scopeMetrics": [{"metrics": [{"name": "x", "summary": {}}]}]}]}
    ).encode()
    with pytest.raises(OtlpError, match="unsupported metric type"):
        read_points(data)
