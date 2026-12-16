"""Driver for bedrock-python: runs one canitrace scenario against the mock (ADR-0013, ADR-0022).

One non-streamed ``client.converse`` per model call on a ``bedrock-runtime`` client from boto3, with
retries off (``total_max_attempts=1``), so a 429 stays one request. The sandbox wiring comes from
the environment, read by botocore itself: AWS_ENDPOINT_URL_BEDROCK_RUNTIME (the mock), dummy
AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY (the SDK signs with them, the mock checks no signature)
and AWS_DEFAULT_REGION; OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and
CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER (baked into the image). The bootstrap, the
pipeline check, the exit codes and the flush at exit are shared with the other Python drivers
(``canitrace_driver``, from subjects/_shared/python).

- L0 imports the application's telemetry set-up first (subjects/_shared/python/telemetry.py,
  ADR-0029): the OpenTelemetry SDK with OTLP export, as an application starts it. boto3 and botocore
  emit nothing through it; L0 measures that.
- L3 is started under opentelemetry-instrument, its declared start command, the instrumentation's
  zero-code path. The driver checks the SDK and the instrumentation are in place.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), also under
  opentelemetry-instrument. The driver checks only the SDK: which instrumentations the bundle brings
  is what is measured.
"""

import sys
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from canitrace_driver import (
    CITY_SCHEMA,
    PROMPT,
    TOOL_PROMPT,
    WEATHER_DESCRIPTION,
    SetupError,
    Telemetry,
    main,
    pipeline,
    report,
    run_tool,
    zero_code_bundle,
)

MAX_TOKENS = 64


def native() -> Telemetry:
    """L0: the application's SDK; boto3 has no telemetry setting to leave at its default."""
    return pipeline()


def zero_code() -> Telemetry:
    """L3: the SDK and instrumentation opentelemetry-instrument set up, checked to be in place."""
    from opentelemetry.instrumentation.genai.bedrock import BedrockInstrumentor

    telemetry = pipeline()
    if not BedrockInstrumentor().is_instrumented_by_opentelemetry:
        raise SetupError("zero-code did not instrument Bedrock")
    return telemetry


def client() -> Any:
    config = Config(
        retries={"mode": "standard", "total_max_attempts": 1}, connect_timeout=10, read_timeout=30
    )
    return boto3.client("bedrock-runtime", config=config)


def converse(name: str) -> dict[str, Any]:
    return client().converse(
        modelId=name,
        messages=[{"role": "user", "content": [{"text": PROMPT}]}],
        inferenceConfig={"maxTokens": MAX_TOKENS},
    )


def chat(name: str) -> int:
    response = converse(name)
    usage = response["usage"]
    report(
        outcome="completed",
        stop_reason=response["stopReason"],
        input_tokens=usage["inputTokens"],
        cache_read_input_tokens=usage.get("cacheReadInputTokens"),
        output_tokens=usage["outputTokens"],
        attempts=response["ResponseMetadata"]["RetryAttempts"] + 1,
    )
    return 0


def chat_throttled(name: str) -> int:
    try:
        converse(name)
    except ClientError as error:
        code = error.response["Error"]["Code"]
        status = error.response["ResponseMetadata"]["HTTPStatusCode"]
        report(outcome="throttled", status=status, code=code)
        return 0 if (status, code) == (429, "ThrottlingException") else 1
    report(outcome="unexpected_success")
    return 1


TOOL_CONFIG: dict[str, Any] = {
    "tools": [
        {
            "toolSpec": {
                "name": "get_weather",
                "description": WEATHER_DESCRIPTION,
                "inputSchema": {"json": CITY_SCHEMA},
            }
        }
    ]
}


def tool_call(name: str) -> int:
    """tool.call: one tool round trip, the application running the tool, as the Converse API's
    tool use guide shows it: the tool configuration on every request, the model's message
    appended, then a user message with one ``toolResult`` per ``toolUse``."""
    bedrock = client()
    messages: list[Any] = [{"role": "user", "content": [{"text": TOOL_PROMPT}]}]
    config = {"maxTokens": MAX_TOKENS}
    first = bedrock.converse(
        modelId=name, messages=messages, toolConfig=TOOL_CONFIG, inferenceConfig=config
    )
    reply = first["output"]["message"]
    uses = [block["toolUse"] for block in reply["content"] if "toolUse" in block]
    results = [
        {
            "toolResult": {
                "toolUseId": use["toolUseId"],
                "content": [{"text": run_tool(use["name"], use["input"])}],
                "status": "success",
            }
        }
        for use in uses
    ]
    messages += [reply, {"role": "user", "content": results}]
    second = bedrock.converse(
        modelId=name, messages=messages, toolConfig=TOOL_CONFIG, inferenceConfig=config
    )
    stop_reasons = [first["stopReason"], second["stopReason"]]
    report(outcome="completed", stop_reasons=stop_reasons, tool_results=len(results))
    return 0 if stop_reasons == ["tool_use", "end_turn"] and len(results) == 1 else 1


LAYERS = {"L0": native, "L3": zero_code, "L3-auto": zero_code_bundle}
SCENARIOS = {
    "chat.basic": chat,
    "chat.cached": chat,
    "chat.error": chat_throttled,
    "tool.call": tool_call,
}

if __name__ == "__main__":
    sys.exit(main(LAYERS, SCENARIOS))
