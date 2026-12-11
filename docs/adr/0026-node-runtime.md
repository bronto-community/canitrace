# ADR-0026: Node.js as a subject runtime, and anthropic-node

- Status: accepted
- Date: 2026-12-09, amended 2026-12-10 (bedrock-node, openai-node)
- Amends: ADR-0012 (Images), ADR-0013 (The catalogue, Locks), ADR-0017 (image pins),
  ADR-0019 (Python: bootstrap, locked), ADR-0021 (OBI's configuration, the gate)

## Context

Every subject so far runs on Python. Much GenAI code runs on Node.js, and the vendors' SDKs
there are separate codebases with their own telemetry: the question "what do I get, natively and
with each instrumentation?" has a different answer per runtime. ADR-0013 already expected "an
npm subject has a `package-lock.json` and a Node driver"; nothing in the harness could build,
lock or run one. The first is the official Anthropic SDK for TypeScript and JavaScript,
`@anthropic-ai/sdk`, against the Anthropic Messages mock that anthropic-python already uses
(ADR-0018), so the two runtimes' results compare call for call.

Facts, checked on 2026-12-09 against the npm registry, the published tarballs and by running
them (sources in `subjects/anthropic-node/subject.toml`):

- **Node.js.** 26 is the active LTS line; `node:26.14.0-trixie-slim` (Debian trixie, npm
  11.21.3) has a multi-arch index digest like the Python pin. It has `mkfifo` and GNU `env`
  (coreutils), and Node.js 26 has `process.execve`.
- **The SDK.** `@anthropic-ai/sdk` 1.18.0 (2026-12-07) depends on `@opentelemetry/api` and
  traces every API call itself (beta, since 0.134.0), on by default once the application
  registers a tracer provider: one CLIENT span per call (`anthropic.messages.create`, scope
  `com.anthropic.sdk.typescript`), no metrics or logs, and it injects `traceparent` into each
  request. Environment variables configure a client built without the `openTelemetry` option:
  `ANTHROPIC_OPEN_TELEMETRY=false` (off), `..._TRACES_CONTENT_MODE=content` (default
  `metadata_only`), `..._TRACES_MAX_CONTENT_BYTES`, `..._PROPAGATION=false`. `ANTHROPIC_LOG` sets
  the client's log level (default `warn`); its debug log goes to the console, so to stdout,
  with the key redacted. The client exposes what it settled as `client.openTelemetry` and
  `client.logLevel`. Anthropic's documentation warns that `@opentelemetry/instrumentation-undici`
  adds a second `traceparent` unless propagation is off (opentelemetry-js-contrib#3711).
- **The OpenTelemetry instrumentation.** `@opentelemetry/instrumentation-anthropic` 0.3.1
  (2026-12-03) declares `@anthropic-ai/sdk >=0.65.0 <0.134.0`; its README says later versions
  trace themselves and to use the SDK's tracing instead. Installed next to 0.133.0 under the ESM
  loader hook, it patches `messages.create`; next to 1.18.0 it does not, silently (the
  instrumentation base skips a version out of range without a log line). It is not in the
  zero-code bundle.
- **The zero-code bundle.** `@opentelemetry/auto-instrumentations-node` 0.84.1 (2026-12-03): one
  npm package with about fifty instrumentations (`openai`, `undici`, `http`, `net`,
  `runtime-node`, ...; none for anthropic) and `NodeSDK` 0.302.0, started by its `register`
  entry point and configured by `OTEL_*` variables. opentelemetry.io documents
  `node --require .../register app.js`; for ES modules, opentelemetry-js `doc/esm-support.md`
  documents `node --experimental-loader=@opentelemetry/instrumentation/hook.mjs --import
  @opentelemetry/auto-instrumentations-node/register app.js`. All resource detectors are on by
  default, the cloud ones included.
- **The application's SDK.** `@opentelemetry/sdk-node` 0.302.0 (`NodeSDK`) with the OTLP/HTTP
  protobuf exporters 0.302.0, `sdk-metrics` and `sdk-logs` 3.1.2, `@opentelemetry/api` 1.10.0
  (which now carries the logs API). In the 3.x packages `BatchLogRecordProcessor` takes an
  options object (`{ exporter }`).
- **OBI** v1.0.0 lists Node.js among the runtimes it instruments; for plain HTTP it reads the
  socket calls of any process, as for Python.

## Decision

### The runtime

A runtime is now a table in the catalogue (`catalogue.RUNTIMES`): its package ecosystem, its
one lock format and the build argument that passes its pinned image to a subject's
Dockerfile.

| runtime | image key | ecosystem | lock format | build argument |
| --- | --- | --- | --- | --- |
| `python` | `python` | `pypi` | `requirements-txt` | `PYTHON_IMAGE` |
| `node` | `node` | `npm` | `npm-package-lock` | `NODE_IMAGE` |

The loader refuses an unknown runtime, a lock format that is not the runtime's, and a subject
or layer package from another ecosystem (OBI's image excepted). The Python subjects' Dockerfiles
are unchanged, so their images and published results stay as they are. `language` stays a free
slug for the reader (`javascript` for anthropic-node; the site shows it next to the package),
and `runtime` says what runs it. Shared driver code moves from `subjects/_shared/<language>/`
to `subjects/_shared/<runtime>/`: it is runtime code (a Node.js ES module, not browser
JavaScript). For Python both are `python`, so nothing moves.

The pin is `node:26.14.0-trixie-slim@sha256:...` in `runner/images.Dockerfile`, under the key
`node`. Dependabot proposes its patch updates and digest refreshes, not new minors or majors,
as for Python: a new Node.js minor changes the measured runtime. The run manifest's runtime
version is the tag's version (`26.14.0`).

### npm locks

Each layer of a Node.js subject is an npm project: `<layer>/package.json` with exact versions
of the subject, the application's OpenTelemetry pipeline and the layer's packages, and
`<layer>/package-lock.json`, the layer's declared `lock`. The image installs it with
`npm ci --ignore-scripts --omit=dev`: npm checks every tarball against the lock's integrity
hash, installs nothing the lock does not name, and runs no lifecycle script. The network is
used during the build only, as for pip.

The loader requires lockfile version 3, a `package.json` next to the lock, and for every
package a tarball from the npm registry with a sha512 integrity hash. Versions are read by
install path (`@scope/name` at the top, `a/node_modules/b` nested), so "every other layer keeps
L0's pins" (ADR-0013) means the same version at the same place in the tree. A test keeps the
lock's root dependencies equal to `package.json`, every version there exact. L1 adds nothing,
so its two files equal L0's byte for byte.

Locks are made by `tools/refresh_locks.py`, which now handles both formats (`--subject ID`,
`--check` as before). npm has no constraints file, so: L0's lock is removed and resolved afresh
from its `package.json` (`npm install --package-lock-only --ignore-scripts --no-audit --no-fund
--lockfile-version=3`, the analogue of `--upgrade`), then every other layer starts from a copy
of L0's new lock and npm adds only the layer's packages, keeping what is locked. npm runs in the
pinned Node.js image (`docker run`, network on, the scratch layer directory mounted), so every
lock is written by the same npm, whatever the maintainer has installed. Subject locks stay out
of Dependabot (ADR-0017).

### The driver

`subjects/_shared/node/canitrace-driver.mjs` is `canitrace_driver.py` for Node.js: plain ES
modules, no build step, copied next to the driver. It starts `NodeSDK` with the service name,
an OTLP/HTTP protobuf exporter per signal (each wrapped to record failed exports), no
instrumentations unless the layer gives some, and the SDK's defaults otherwise (resource
detectors, W3C propagation, `AsyncLocalStorage` context). At exit it force-flushes and shuts
down the global tracer, meter and logger providers, whoever set them up, with the same exit
codes 0 to 3. For pipelines the driver did not build (L3-auto) it records errors of the
OpenTelemetry diagnostic logger as failed exports. The driver imports the provider SDK only
after its layer's telemetry is set up, as an application loads telemetry first, so a loader
hook can see the import. `launch.sh` runs `node driver.mjs` in the installed project.

anthropic-node's driver makes anthropic-python's calls: one non-streamed `messages.create`
with `max_tokens` 64, `maxRetries: 0` and a 30 second timeout, expecting `RateLimitError` for
chat.error, and prints the same facts.

### Layers of anthropic-node

- **L0**: the SDK as is, `NodeSDK` started by the driver; its tracing is on by default. The
  driver checks that the client settled `traces.enabled`.
- **L1**: `ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=content` and `ANTHROPIC_LOG=debug`,
  anthropic-python's L1. Propagation is already on; the content cap's default is far above the
  scenarios' content. The driver checks both settings on the client.
- **No L2**: Anthropic publishes no separate OpenTelemetry package for the SDK.
- **L3**: `@opentelemetry/instrumentation-anthropic` 0.3.1 against the current SDK, registered
  with `NodeSDK` as its README shows, the driver started with OpenTelemetry's ESM loader hook
  (`--experimental-loader=@opentelemetry/instrumentation/hook.mjs`, as esm-support.md documents;
  the driver is an ES module). It declines the SDK. This is ADR-0023's case and handled the same
  way: measured as released, not against an old SDK, not forced. The driver goes ahead only
  when the instrumentation is enabled, `messages.create` is not patched, and the installed
  version is outside every range the instrumentation's module definitions declare; it says so on
  stderr, and anything else exits 3. Whether to turn the SDK's tracing off: ADR-0013 sets L3 up
  "the way its documentation shows, with its default settings". anthropic-python's L3 turns the
  SDK's tracing off because that instrumentation's README says to do so to keep it. This README
  says the opposite for these versions (use the SDK's tracing), and nothing in it turns the SDK
  off, so L3 leaves it on and its configuration is empty. L3 therefore measures what a user who
  installs the instrumentation today gets: the SDK's own spans, nothing from the
  instrumentation. A docker test requires the decline on stderr in every L3 run; when a release
  covers the SDK, the exception is no longer taken and L3 is measured again (and then the
  question of the SDK's own tracing is revisited with that release's documentation).
- **L3-auto**: Node.js's zero-code bundle is `@opentelemetry/auto-instrumentations-node` (the
  definition ADR-0019 left open for other languages): one package whose version the lock pins,
  so there is no bootstrap step and no generated input. It starts as esm-support.md starts it
  for an ES module application, `node --experimental-loader=@opentelemetry/instrumentation/hook.mjs
  --import @opentelemetry/auto-instrumentations-node/register`; the loader flag is that
  document's, not a setting of the bundle. Its configuration is `OTEL_SERVICE_NAME` only: OTLP/HTTP
  protobuf is already its default protocol. The SDK's own tracing and propagation stay at their
  defaults, as for anthropic-python's L3-auto. The driver checks only that the bundle installed
  SDK providers.
- **OBI**: L0 with OBI next to it, as for every subject.

### OBI for Node.js

The OBI configuration instruments `*node*` for the `node` runtime; everything else is the
Python configuration. Node.js cannot fork, so its gate (`obi.NODE_GATE`, run by the image's
`node` as `node -e`) keeps the Python gate's protocol with a second process: the gate spawns a
waiting `node` (OBI's one poll finds both), which reports over IPC that its handler is in place
and disconnects. On `SIGUSR1` the gate forwards the signal and the waiting process replaces
itself, same PID, with `process.execve` through `env --default-signal=PIPE,XFSZ`, which resets
the two signals Node.js ignores, as the Python gate does, and leaves the IPC variables out of
the environment. The gate writes the exit code to the FIFO (`mkfifo`) and exits with it on
`SIGUSR2`; a timer keeps it alive until then. `obi.GATES` maps each runtime to its gate's
command. A unit test runs the Node.js gate's protocol where `node` and GNU `env` exist (CI's
Linux runners); the OBI docker tests run it for real.

### CI

No workflow change: `subject_ids()` lists anthropic-node, so the matrix gets a
`sandbox (anthropic-node)` job, and its docker tests (`tests/sandbox/test_measure_anthropic_node.py`
and the OBI tests) are parametrized with the subject. The bootstrap image test is for Python
subjects only.

### Results of a try run on 2026-12-09

Docker Desktop, the docker tests' two repeats per scenario (golden
`tests/fixtures/golden/measure/anthropic-node.json`), and a one-repeat trial of every layer and
scenario on 2026-12-10 with the same outcomes, capability and conformance passes out of
the scored checks, summed over the three scenarios:

- L0, L1, L3 and L3-auto: 26 of 36 and 23 of 33, exactly anthropic-python's L0, L1 and L3-auto.
  Every layer's GenAI telemetry is the SDK's own CLIENT span (scope
  `com.anthropic.sdk.typescript`): provider, operation, models, response id, token counts with
  cache reads, `error.type` and an error status pass; `span.name` fails (the span is named after
  the SDK method, not `chat <model>`), `call.finish_reasons` and both metrics are missing (the
  SDK reports no finish reason attribute and has no metrics).
- L3: the instrumentation declines 1.18.0 (stderr names `>=0.65.0 <0.134.0`), so L3 equals L0.
  anthropic-python's L3, whose instrumentation supports its SDK, scores 36 of 36 and 33 of 33.
- L3-auto: the bundle adds an undici CLIENT span for the fetch (child of the SDK's span), a
  `net` span for its TCP connection, HTTP client duration metrics and Node.js runtime metrics;
  no GenAI telemetry of its own. With the SDK's propagation and the undici instrumentation both
  on, each request carries **two `traceparent` headers** (the SDK's span and the undici span,
  seen with a raw-header probe outside the harness; the mock journals header names as a set, so
  the evidence cannot show it), which Anthropic's documentation warns about.
- OBI: 32 of 36 and 31 of 33, like anthropic-python: OBI's span comes next to the SDK's on a
  success (`span.single` fails), and the 429, which carries no Anthropic header, is not
  recognised.

## Consequences

- A second runtime needs data, a driver and one row of `RUNTIMES`; a third will need its own
  lock format and gate, which the loader refuses until they exist.
- Node.js locks are refreshed with Docker (the pinned image's npm), like L3-auto's bootstrap
  for Python.
- The two Anthropic SDKs now compare directly: same mock, same calls, same rubric.
- L3 of anthropic-node shows that the OpenTelemetry project's released instrumentation does not
  cover the current SDK and leaves the SDK's own tracing as the only telemetry; L3-auto shows the
  duplicate `traceparent` a user of the bundle gets by default.
- `--experimental-loader` prints an ExperimentalWarning on Node.js 26 that suggests
  `module.register()`; when esm-support.md moves, L3 and L3-auto follow it.

## Amendment, 2026-12-10: bedrock-node

The second Node.js subject is `bedrock-node`: the AWS SDK for JavaScript v3,
`@aws-sdk/client-bedrock-runtime` 3.1188.0 (2026-12-09), calling Bedrock Runtime's Converse API
against the Converse mock of bedrock-python (ADR-0022), unchanged, with bedrock-python's call:
one non-streamed `ConverseCommand` for `amazon.nova-micro-v1:0`, `maxTokens` 64, retries off
(`maxAttempts: 1`), `ThrottlingException` expected for chat.error, the same facts printed. Its
`not_applicable` checks are bedrock-python's (no response id or model in Converse). Research
dated 2026-12-10, sources in `subjects/bedrock-node/subject.toml`.

### Two differences from boto3 the harness has to meet

- **The region.** The JavaScript SDK reads its region from `AWS_REGION` only
  (`@smithy/core`'s config submodule); boto3 reads `AWS_DEFAULT_REGION`. Without a region the
  SDK falls back to the instance metadata service, which the sandbox cannot reach. The Bedrock
  wiring (`runner.plan._provider_wiring`) now sets both to `us-east-1`, and `AWS_REGION` is
  reserved. The run environment is not part of a manifest or result, and boto3 is given the same
  region it had, so bedrock-python's results stand. The endpoint (`AWS_ENDPOINT_URL_BEDROCK_RUNTIME`,
  the SDK's per-service variable) and the dummy credentials were already read by both SDKs.
- **HTTP/2.** Bedrock Runtime's client defaults to the SDK's HTTP/2 handler (`NodeHttp2Handler`
  in its runtime configuration; the STS client, for one, defaults to HTTP/1.1): on the real API's
  https endpoint it negotiates HTTP/2 through TLS; on the mock's plain http endpoint it opens
  HTTP/2 without TLS (prior knowledge), which the mock, an HTTP/1.1 server, cannot answer
  (`ERR_HTTP2_ERROR`). Teaching every mock h2c would change the mocks for one client, so the
  driver gives the client the SDK's HTTP/1.1 handler instead (`NodeHttpHandler` from
  `@smithy/node-http-handler` 4.14.2, the version the SDK pulls in, now a direct dependency of
  every layer), as the SDK's documentation configures a handler. The SDK's middleware, and so
  everything the AWS SDK instrumentation sees, is the same with either handler; what differs is
  below it: L3-auto's HTTP instrumentation patches `http`, not `http2`, so its HTTP span exists
  here and would not against the real API, and OBI sees HTTP/1.1 where the real call is HTTP/2
  in TLS. Both are said with the results.

### Layers of bedrock-node

- **L0**: the SDK as is, `NodeSDK` started by the shared bootstrap
  (`subjects/_shared/node/telemetry.mjs`, ADR-0029). It has no telemetry: it does not depend
  on `@opentelemetry/api`, and its only diagnostic output is a `logger` passed in code.
- **No L1**: no telemetry option, as for boto3.
- **No L2**: AWS Distro for OpenTelemetry JavaScript
  (`@aws/aws-distro-opentelemetry-node-autoinstrumentation` 0.15.0, 2026-11-21, maintained) is,
  like its Python sibling (ADR-0022), a distribution of the OpenTelemetry project's packages. It
  pins `@opentelemetry/instrumentation-aws-sdk` 0.74.0 (L3 measures 0.81.1),
  `auto-instrumentations-node` 0.77.0, `sdk-node` 0.219.0 and `@opentelemetry/api` 1.9.1, all
  below L0's pipeline. Its only change to the Bedrock Runtime extension adds InvokeModel
  attributes for AI21 Jamba models; its other Bedrock extensions are for the control plane,
  Agents and AgentCore. Nothing for Converse, so not an instrumentation of AWS's own.
- **L3**: `@opentelemetry/instrumentation-aws-sdk` 0.81.1, the OpenTelemetry project's only
  Bedrock instrumentation for Node.js: its Bedrock Runtime extension covers Converse,
  ConverseStream, InvokeModel and InvokeModelWithResponseStream. Registered alone with `NodeSDK`
  as its README shows, default options, the driver started with the ESM loader hook as for
  anthropic-node. The driver checks that it is enabled and has wrapped the client's `send`.
  Python has two project packages for Bedrock and measures one per layer (ADR-0022); Node.js has
  one, which the zero-code bundle includes at the same release, so L3 and L3-auto differ only
  by what the bundle adds around it.
- **L3-auto**: `@opentelemetry/auto-instrumentations-node` 0.84.1, started as for
  anthropic-node, `OTEL_SERVICE_NAME` only.
- **OBI**: L0 with OBI next to it. As for bedrock-python, OBI v1.0.0 recognises Bedrock by an
  InvokeModel header or an AWS host, neither of which a Converse call to the mock has.
- **Not measured** (L4, third-party): `@arizeai/openinference-instrumentation-bedrock` 0.5.15
  (OpenInference attributes, not GenAI semconv) and `@traceloop/instrumentation-bedrock` 0.27.0
  (2026-06-01, nothing since, InvokeModel only).

### Results of a try run on 2026-12-10

Docker Desktop, the docker tests' two repeats per scenario (golden
`tests/fixtures/golden/measure/bedrock-node.json`) and a one-repeat trial of every layer and
scenario with the same outcomes; capability and conformance passes out of the scored checks
(two checks per success not applicable), summed over the three scenarios:

- L0 and OBI: 0 of 32 and 0 of 29, as bedrock-python's. The SDK emits nothing; OBI exports an
  HTTP client span and recognises no Bedrock call; on chat.error its `error.type` is on that
  non-call span, so the check fails.
- L3: 27 of 32 and 18 of 29. One CLIENT span `chat amazon.nova-micro-v1:0` with operation,
  request model, finish reason (`end_turn`), token counts and both metrics. Capability misses
  chat.cached's input tokens (Bedrock's `inputTokens`, 30, without the 1280 cached ones, on the
  span and the token-usage metric) and its cache-read tokens (not reported at all), and
  chat.error's `error.type` and operation-duration metric (the error path sets the span's status
  and records the exception, nothing else). Conformance also fails the provider (`gen_ai.system`,
  on spans and metrics) and so both metrics on every success. bedrock-python's L3-auto, the
  botocore extension, scores 30 of 32 and 20 of 29: it reports cache reads, an `error.type` and
  the error's duration.
- L3-auto: the same 27 of 32 and 18 of 29, the same Converse span from the same release, except
  that chat.error's `error.type` now fails instead of missing: the HTTP instrumentation's span for
  the 429 carries `error.type`, and that is not the call span. The bundle adds HTTP client spans,
  a `tcp.connect` span, `http.client.request.duration` and Node.js runtime metrics. Under the ESM
  loader hook each request has **two nested HTTP CLIENT spans** (`POST`, the same URL): the
  `http` module is patched twice, once through the loader hook and once through `require`. A
  probe in the same image without the loader flag has one; nothing in this subject is an ES
  module the hook is needed for (the SDK loads as CommonJS), but the start is esm-support.md's
  for an ES module application, as for anthropic-node, so L3-auto keeps it. Against the real API
  the default HTTP/2 handler would bypass the HTTP instrumentation, so neither HTTP span would
  exist there (above).

## Amendment, 2026-12-10: openai-node

The third Node.js SDK subject is `openai-node`: the official OpenAI SDK for TypeScript and
JavaScript, `openai` 7.72.0 (2026-12-09), against the OpenAI Chat Completions mock of
openai-python (ADR-0011), unchanged, with openai-python's call: one non-streamed
`chat.completions.create` with `maxRetries: 0` and a 30 second timeout, `RateLimitError`
expected for chat.error, the same facts printed. The subject declares no `api`, so it is
`openai.chat_completions`. Research dated 2026-12-10, sources in
`subjects/openai-node/subject.toml`.

### Layers of openai-node

- **L0**: the SDK as is, `NodeSDK` started by the shared bootstrap
  (`subjects/_shared/node/telemetry.mjs`, ADR-0029). It has no telemetry: it has no
  dependencies (its peer dependencies are optional), imports nothing from OpenTelemetry and
  injects no trace context.
- **L1**: `OPENAI_LOG=debug`, openai-python's L1: the client logs every request and response to
  the console (stdout), credentials redacted. The driver checks the client's `logLevel`.
- **No L2**: OpenAI publishes no OpenTelemetry package for the SDK.
- **L3**: `@opentelemetry/instrumentation-openai` 0.24.1 (2026-12-03), registered with `NodeSDK`
  as its README shows in the layer's bootstrap (`L3/telemetry.mjs`), with the ESM loader hook,
  as anthropic-node's L3. Its release, and its
  source on main on 2026-12-10, patch `openai` `>=4.19.0 <7`; `openai` 7.0.0 was released on
  2026-07-27. It is maintained (a release a month), so it is measured as released and declines
  the SDK, ADR-0023's case handled as for anthropic-node (ADR-0029): the driver goes ahead
  unpatched only when `chat.completions.create` is not wrapped and the installed version is
  outside every range a disabled instance of the instrumentation declares, and says so on
  stderr; a docker test requires that
  line in every L3 run. When a release covers `openai` 7, the exception is no longer taken and
  L3 is measured again.
- **L3-auto**: `@opentelemetry/auto-instrumentations-node` 0.84.1, started as for
  anthropic-node, `OTEL_SERVICE_NAME` only. Its `openai` instrumentation is the same 0.24.1 and
  declines the SDK the same way, silently (unlike Python's bootstrap, ADR-0019, the Node.js
  instrumentation base checks the version range at load).
- **OBI**: L0 with OBI next to it, as for every subject.
- **Not measured** (L4, third-party): `@arizeai/openinference-instrumentation-openai` 4.7.3
  (OpenInference attributes) and `@traceloop/instrumentation-openai` 0.27.0 (2026-06-01, nothing
  since).

### Results of a try run on 2026-12-10

Docker Desktop, the docker tests' two repeats per scenario (golden
`tests/fixtures/golden/measure/openai-node.json`); capability and conformance passes out of the
scored checks, summed over the three scenarios:

- L0, L1 and L3: 0 of 36 and 0 of 33. Nothing is exported at all, no span, metric or log;
  L1's debug log goes to the console only. The requests carry no `traceparent`.
- L3-auto: 0 of 36 and 0 of 33. The bundle exports the undici CLIENT span for the fetch (with
  `error.type` `429` on chat.error, which fails `error.type` because it is not a call span), a
  `net` span, HTTP client and Node.js runtime metrics, and no GenAI telemetry. Only its requests
  carry `traceparent`. openai-python's L3-auto, whose out-of-range `openai-v2` is loaded anyway,
  has GenAI spans; here the declining instrumentation leaves none.
- OBI: 36 of 36 and 33 of 33, like openai-python and vercel-ai-node: the mock's `openai-*`
  headers identify the call, and nothing else in the process makes a call span.

The verdict is OBI, decided by capability, with L0 the runner-up by preference at 0 and 0.
