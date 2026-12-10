"""What the site calls each layer (ADR-0027): a reader picks a setup, not a layer id."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Setup:
    name: str
    """The setup as a reader knows it, such as "OpenTelemetry instrumentation"."""
    detail: str
    """What the layer measures, in the catalogue's terms."""
    lead: str
    """The start of "With ... you get to 89"."""
    outside: bool = False
    """It runs next to the application, not in its process."""


SETUPS = {
    "L0": Setup("Built in", "Native, default settings", "With the SDK as installed"),
    "L1": Setup(
        "Built in, all options on",
        "Native, all telemetry options on",
        "With its own telemetry options all on",
    ),
    "L2": Setup(
        "Vendor instrumentation",
        "Instrumentation from the subject's vendor",
        "With the vendor's instrumentation",
    ),
    "L3": Setup(
        "OpenTelemetry instrumentation",
        "OpenTelemetry project instrumentation",
        "With OpenTelemetry instrumentation",
    ),
    "L3-auto": Setup(
        "OpenTelemetry zero-code bundle",
        "OpenTelemetry zero-code bundle (opentelemetry-bootstrap), as shipped",
        "With the OpenTelemetry zero-code bundle",
    ),
    "OBI": Setup(
        "eBPF instrumentation (OBI)",
        "OpenTelemetry eBPF Instrumentation (OBI), outside the process",
        "With eBPF instrumentation (OBI)",
        outside=True,
    ),
}

OUT_OF_THE_BOX = "L0"
"""The layer that is "out of the box": the SDK as installed, in an application that runs the
OpenTelemetry SDK with OTLP export and nothing added for this SDK (ADR-0027)."""


def setup(layer: str) -> Setup:
    """The setup of a layer; a layer the site does not know yet goes by its id."""
    return SETUPS.get(layer, Setup(layer, layer, f"With {layer}"))


def outside(layer: str) -> bool:
    return setup(layer).outside
