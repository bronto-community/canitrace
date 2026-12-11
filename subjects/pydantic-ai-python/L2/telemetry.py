"""Pydantic Logfire for this application, and its Pydantic AI integration.

Import it first in your entry point (`import telemetry`). Logfire sets up OpenTelemetry itself;
LOGFIRE_SEND_TO_LOGFIRE=false keeps it from sending to Logfire, and its exporters read where to
send from OTEL_EXPORTER_OTLP_ENDPOINT.
"""

import logfire

logfire.configure()
logfire.instrument_pydantic_ai()
