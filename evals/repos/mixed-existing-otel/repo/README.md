# welcome

Writes a one-line welcome message for a new volunteer at the community library, with the OpenAI
API. The application also exports its own spans and metrics over OTLP (OpenTelemetry SDK,
OTLP/HTTP), set up in `welcome/telemetry.py`: one span, `welcome.compose`, around its own work.

```sh
pip install -r requirements.txt
export OPENAI_API_KEY=...
python app.py
```

Settings (environment): `OPENAI_MODEL` (default `gpt-5-mini`), `OPENAI_MAX_RETRIES` (default 0:
the caller retries), `OPENAI_TIMEOUT` in seconds, the client's own `OPENAI_API_KEY` and
`OPENAI_BASE_URL`, and OpenTelemetry's `OTEL_SERVICE_NAME` and `OTEL_EXPORTER_OTLP_ENDPOINT`.

Dependencies are pinned in `requirements.txt`, compiled from `requirements.in` with
`uv pip compile` (the command is in its header).

Tests run offline: `python -m unittest discover -s tests`.
