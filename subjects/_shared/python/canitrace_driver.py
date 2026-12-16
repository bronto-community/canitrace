"""What every Python driver shares: loading the layer's bootstrap, checking the pipeline, the exit.

Copied into each Python subject image as the module ``canitrace_driver`` (see the subject's
Dockerfile and ADR-0013). A driver declares its layers and scenarios and hands them to `main`,
which runs one scenario and exits the way ADR-0013 describes:

- 0 when the scenario went as scripted, 1 for any other outcome of the scenario,
- 2 for an unknown scenario or layer,
- 3 when the layer's telemetry is not set up as declared, or could not be exported or flushed.

The driver sets up no telemetry itself (ADR-0029). The layer's declared setup does: its start
command (``opentelemetry-instrument`` for a zero-code layer) or its bootstrap file, the plain
set-up a user adds, which `main` imports before anything else runs, as an application imports
its telemetry first. A layer's check then finds the pipeline that set-up installed
(`installed_sdk`) and counts the errors its exporters log as failed exports (`watch_errors`).

stdout gets one JSON line of facts the mock served, never message content.
"""

import importlib
import json
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from opentelemetry import metrics, trace

try:  # The logs API and SDK left their private modules in OpenTelemetry Python 1.46.
    from opentelemetry.logs import get_logger_provider
    from opentelemetry.sdk.logs import LoggerProvider
except ImportError:  # 1.45 and earlier
    from opentelemetry._logs import get_logger_provider
    from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider

PROMPT = "Say hello."
TOOL_PROMPT = "What is the weather in Paris?"
"""tool.call: the question that makes the model ask for get_weather once (ADR-0033)."""
AGENT_PROMPT = "What is the weather and the local time in Paris?"
"""agent.loop: the question for weather_agent, which asks for get_weather, then get_time."""
AGENT_NAME = "weather_agent"
CITY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"city": {"type": "string", "description": "The city, for example Paris."}},
    "required": ["city"],
}
"""The JSON schema of both tools' input, for SDKs that declare tools as JSON schema."""
WEATHER_DESCRIPTION = "Get the current weather in a city."
TIME_DESCRIPTION = "Get the current local time in a city."
FLUSH_MILLIS = 10_000
BOOTSTRAP_ENV = "CANITRACE_BOOTSTRAP"
"""The layer's bootstrap module, named by the runner from the layer's declared setup."""
export_failures: list[str] = []


class SetupError(RuntimeError):
    """The layer's telemetry is not set up as declared."""


class Flushable(Protocol):
    def force_flush(self, timeout_millis: int = ...) -> bool: ...

    def shutdown(self) -> Any: ...


@dataclass
class Telemetry:
    """What a layer set up: the providers to flush and shut down at exit, in that order.

    ``drain`` runs first, after the scenario: it hands telemetry a framework still buffers
    (for example in a background thread) to the providers.
    """

    providers: Sequence[Flushable]
    drain: Callable[[], None] = field(default=lambda: None)


def installed_sdk() -> Telemetry:
    """The global providers the layer's set-up installed, checked to be the SDK's.

    Their exporters are not the driver's, so call `watch_errors` to see failed exports.
    """
    providers = (trace.get_tracer_provider(), metrics.get_meter_provider(), get_logger_provider())
    if not (
        isinstance(providers[0], TracerProvider)
        and isinstance(providers[1], MeterProvider)
        and isinstance(providers[2], LoggerProvider)
    ):
        raise SetupError(f"the OpenTelemetry SDK is not installed: {providers}")
    return Telemetry(providers)


def pipeline(*loggers: str) -> Telemetry:
    """The SDK the layer's set-up installed, with failed exports watched (and errors these
    loggers report, for frameworks that drop telemetry with only a log line)."""
    watch_errors(*loggers)
    return installed_sdk()


def zero_code_bundle() -> Telemetry:
    """L3-auto: the SDK opentelemetry-instrument set up, whatever the bundle instruments.

    The bundle's choice of instrumentations is what L3-auto measures (ADR-0019), so the driver
    requires none of them; it checks only that the distro installed SDK providers.
    """
    return pipeline()


class _ErrorLog(logging.Handler):
    """Records every error a logger reports, such as a failed export."""

    def emit(self, record: logging.LogRecord) -> None:
        export_failures.append(f"{record.name}: {record.getMessage()}")


def watch_errors(*loggers: str) -> None:
    """Count errors these loggers report as failed exports.

    The driver builds no exporter, so this is how it sees one fail; also for frameworks that
    drop telemetry with only a log line.
    """
    for name in ("opentelemetry", *loggers):
        logging.getLogger(name).addHandler(_ErrorLog(logging.ERROR))


def get_weather(city: str) -> str:
    """Get the current weather in a city.

    Args:
        city: The city, for example Paris.
    """
    return f"Sunny, 21 degrees Celsius in {city}."


def get_time(city: str) -> str:
    """Get the current local time in a city.

    Args:
        city: The city, for example Paris.
    """
    return f"It is 14:00 in {city}."


TOOLS: dict[str, Callable[[str], str]] = {"get_weather": get_weather, "get_time": get_time}
"""The scenarios' tools: fixed, local functions with no I/O (ADR-0033). A driver whose
application runs the tool looks it up here by the name the model asked for."""


def run_tool(name: str, arguments: Mapping[str, Any]) -> str:
    """Run the tool the model asked for, as an application does."""
    return TOOLS[name](str(arguments["city"]))


def report(**facts: object) -> None:
    print(json.dumps(facts, sort_keys=True), flush=True)


def _shutdown(telemetry: Telemetry) -> bool:
    """Drain, flush and shut down every provider; False if anything was not exported."""
    try:
        telemetry.drain()
    except Exception as error:  # any failure to drain is a failed export
        export_failures.append(f"drain: {error!r}")
    flushed = all([p.force_flush(FLUSH_MILLIS) for p in telemetry.providers])
    for provider in telemetry.providers:
        provider.shutdown()
    return flushed and not export_failures


def load_bootstrap() -> None:
    """Import the layer's bootstrap module, if it has one, as the application's first import."""
    name = os.environ.get(BOOTSTRAP_ENV, "")
    if name:
        importlib.import_module(name)


def main(
    layers: Mapping[str, Callable[[], Telemetry]], scenarios: Mapping[str, Callable[[str], int]]
) -> int:
    """Load the layer's set-up and check it, run the scenario the runner asked for, flush, exit."""
    layer = os.environ.get("CANITRACE_LAYER", "")
    scenario = os.environ.get("CANITRACE_SCENARIO", "")
    if layer not in layers or scenario not in scenarios:
        print(f"unknown layer {layer!r} or scenario {scenario!r}", file=sys.stderr)
        return 2
    load_bootstrap()
    try:
        telemetry = layers[layer]()
    except SetupError as error:
        print(error, file=sys.stderr)
        return 3
    try:
        code = scenarios[scenario](os.environ["CANITRACE_REQUEST_MODEL"])
    finally:
        exported = _shutdown(telemetry)
    if not exported:
        print(f"telemetry not exported: {export_failures}", file=sys.stderr)
        return 3
    return code
