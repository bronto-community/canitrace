# Bedrock fixtures

Fixtures that check the Amazon Bedrock Converse mock against the real API (ADR-0022).

## The service model (fidelity B)

AWS publishes a machine-readable model of every service API, and botocore ships it:
`botocore/data/bedrock-runtime/2023-09-30/service-2.json` (botocore 1.44.20, a dev dependency
through boto3). `tests/test_mock_fidelity_bedrock.py` reads it with botocore's loader, so nothing
is copied here: every mock success must have the shape of `ConverseResponse` (only modelled
members, required members present, JSON types and enum values as modelled), and every error
must name, in `x-amzn-ErrorType`, an exception `Converse` can raise, with that exception's
modelled HTTP status, and have its shape (`{"message": ...}`). Upgrading boto3 updates the model.

The model does not say which headers a reply carries, and some details of the wire format are
not in it. These were taken from responses recorded from the real API by the OpenTelemetry
project's Bedrock instrumentations (VCR cassettes, `tests/cassettes/test_converse_*.yaml` in
`opentelemetry-python-contrib`'s botocore instrumentation and `opentelemetry-python-genai`'s
Bedrock instrumentation, 2025 and 2026):

- a success carries `Content-Type`, `Date` and `x-amzn-RequestId` (a UUID), and no
  `X-Amzn-Bedrock-*` header (those token-count headers belong to InvokeModel);
- an error carries `x-amzn-ErrorType: <Exception>:http://internal.amazon.com/coral/com.amazon.bedrock/`
  and a body with only `message`;
- `usage` has no cache counts when the request has no cache point.

The throttling message, "Too many requests, please wait before trying again.", is the one AWS
quotes in its guide to Bedrock throttling.

## Recorded responses (fidelity C)

`recorded/` holds responses recorded on 2026-12-09 from `amazon.nova-micro-v1:0` in `us-east-1`
(chat.basic 200, chat.cached 200, chat.error 400). To record again, with AWS credentials in
boto3's default chain (environment, `~/.aws` profile, SSO) for an account with access to the
model:

```
uv run python -m tools.record_bedrock --model amazon.nova-micro-v1:0 --region us-east-1
```

The tool records the response bodies, redacted (generated text, error messages), the status, the
names of the response headers, never their values, and for an error the exception name from
`x-amzn-ErrorType` (`error_type`, added after the first recording, which lacks it).
`tests/test_recordings_privacy.py` checks every recording for account ids, ARNs and other
identifying values; review the files before committing them anyway.

What the 2026-12-09 recording showed (ADR-0022, amendment of that date):

- `usage.totalTokens` counts the cached tokens: `inputTokens + cacheReadInputTokens +
  cacheWriteInputTokens + outputTokens`, as the mock assumed;
- `usage` has members the service model does not declare: `serverToolUsage: {}` on every
  success, and with a cache point the cache counts repeated as `cacheReadInputTokenCount` and
  `cacheWriteInputTokenCount`. The mock serves them; fidelity B accepts these three and no
  other undeclared member. botocore drops them when it parses;
- the headers are the ones listed above (`connection` and `content-length` too); the error has
  `x-amzn-ErrorType` and a body with only `message`.

`chat.error` records the error for a model that does not exist, since a real throttling error
cannot be provoked on demand; it has the error shape of the mock's 429. Its status, 400, is
that of `ValidationException`, the only error Converse is modelled to raise with it.
