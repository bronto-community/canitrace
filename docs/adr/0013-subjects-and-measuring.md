# ADR-0013: Subjects and measuring

- Status: accepted
- Date: 2026-12-07, amended 2026-12-08 (framework subjects; attribute checks on call spans;
  anthropic-python; bedrock-python) and 2026-12-09 (gemini-python, azure-openai-python,
  anthropic-node and the Node.js runtime) and 2026-12-10 (bedrock-node, vercel-ai-node,
  openai-node)

## Context

ADR-0009 to ADR-0012 give us the vocabulary, the documents, the rubric, the mock and the sealed
runner. Nothing yet says how a real SDK becomes a subject, what each layer installs and turns on,
how repeats are run and compared, or where a result is written. The first subject is the official
OpenAI Python SDK (`openai` on PyPI), measured at L0, L1 and L3. The next two are agent and LLM
application frameworks that call that SDK: LangChain (`langchain-python`, L0, L1, L3) and
Pydantic AI (`pydantic-ai-python`, L0, L1, L2).

## Decision

### The catalogue

Each subject is a directory `subjects/<id>/` at the top of the repository:

- `subject.toml`, a `canitrace.subject/1` document: id, title, language, package (ecosystem, name,
  version), runtime (its name and the key of its pinned image in `runner/images.json`), the lock
  format, the scenarios its driver can run, its layers and its declared `not_applicable` checks.
  Each layer has a description, the packages it adds, its configuration (environment variables)
  and its lock file.
- a `Dockerfile`, `FROM` the pinned runtime image, taking `PYTHON_IMAGE` and `LAYER`;
- a driver that runs one scenario, and whatever starts it;
- per layer, `<layer>/requirements.in` and the lock `<layer>/requirements.txt`.

Code that several subjects of one language share lives in `subjects/_shared/<language>/` (a
directory without a `subject.toml`, so not a subject). A subject's Dockerfile copies from it as
the named build context `shared` (`COPY --from=shared ...`); only subjects whose Dockerfile does
get the context, and for them its files count towards the image's content tag.

`subjects/` sits outside the Python package because a subject is not harness code: it holds
Dockerfiles, locks and drivers, later in other languages (an npm subject has a `package-lock.json`
and a Node driver), and none of it belongs in a wheel. The harness already runs only from a git
checkout (ADR-0012), so `canitrace.catalogue` finds `subjects/` next to `src/`.

Loading a subject validates the document against its schema and against its files: the id
matches the directory, the Dockerfile and every lock exist inside the subject directory, each lock
pins the subject and the layer's packages at the declared versions, every package of L0's lock
keeps its version in every other layer's lock (so layers differ only by what they add, ADR-0008),
the runtime image is pinned and the scenarios exist. Native layers (L0, L1) add no packages.
Layer configuration may not use `CANITRACE_` names or the sandbox wiring.

The comments of `subject.toml` record how its layers were chosen: the date of the research and
its sources (see below). The schema has no field for them yet; the site does not show them.

`not_applicable` lists checks with a reviewed reason. It is per subject, not per layer: it says
what the subject cannot do, whatever instruments it. When scoring, it is narrowed to the checks of
the scenario. It is empty for openai-python.

### Locks

Locks are made with `uv pip compile --universal --python-version 3.14 --generate-hashes`, from
the repository root, L0 first; other layers constrain themselves with `-c ../L0/requirements.txt`.
The exact commands are in each `subject.toml`. One universal lock carries the hashes of every
wheel of each pinned version, so the same file installs on linux/amd64 (CI) and linux/arm64
(laptops). The image installs it with `pip --no-deps --require-hashes --only-binary=:all:`.
A test keeps each lock in step with its `requirements.in` and requires hashes. The image digest
and the lock's SHA-256 go into every run manifest, as the runner already does.

*Addendum (lock refresh).* `uv run python -m tools.refresh_locks [--subject ID] [--check]`
regenerates every lock with the command recorded in its own header plus `--upgrade` (L0 first,
L3-auto's `requirements.in` regenerated through Docker first), prints the package changes per
subject (pre-release and major bumps flagged) and, without `--check`, writes them. Direct pins in
`requirements.in` stay: only what they pull in moves. A changed lock needs a re-measure.

### Choosing what each layer installs

What a layer installs is chosen by dated research into what exists for the subject on that date,
never from memory: its native options (L0, L1), first-class instrumentation from its vendor
(L2), and instrumentation from the OpenTelemetry community (L3). Each subject records the date
and the sources of that research in its `subject.toml`. A layer nothing exists for is left out.
Deprecated or frozen packages are not measured, even when they still install: a result for them
would describe software nobody should start using. (L3-auto measures the zero-code bundle as
shipped, deprecated packages included; ADR-0019.) When the research is redone and a package is
replaced, the subject's results for that layer are measured again and replace the old ones.

For openai-python the research is dated 2026-12-07. `openai` 3.65.0 emits no OpenTelemetry
signal and has no vendor instrumentation, so it has no L2. Its only telemetry option is debug
logging through the standard library (L1). The OpenTelemetry community's instrumentation is
`opentelemetry-instrumentation-genai-openai` 1.3b0 from opentelemetry-python-genai, which
continues the frozen `opentelemetry-instrumentation-openai-v2` (L3). Sources: the PyPI pages of
both packages and their repositories, github.com/openai/openai-python and
github.com/open-telemetry/opentelemetry-python-genai.

For langchain-python the research is dated 2026-12-08. The subject is `langchain` 1.5.2 calling
OpenAI through `langchain-openai` 1.8.8 (`ChatOpenAI.invoke`, non-streamed, `max_retries=0`).

- LangChain's own tracing is LangSmith. `langsmith` (0.16.9) is a dependency of
  `langchain-core` and its tracer is part of `langchain-core`; `LANGSMITH_TRACING` turns it on,
  and `LANGSMITH_OTEL_ENABLED` with `LANGSMITH_OTEL_ONLY` makes it export OpenTelemetry spans,
  through the application's global tracer provider when there is one, and send nothing to
  LangSmith. No LangSmith key is needed in that mode. Its `otel` extra asks only for the
  OpenTelemetry SDK and OTLP/HTTP exporter, which every layer has as the application's
  pipeline, so the layer's lock is L0's. This is **L1**: options of software the subject already
  installs, not an instrumentation package added to it (L2). Had the extra pulled in a package
  of the vendor's own, it would have been L2.
- The OpenTelemetry community's instrumentation is
  `opentelemetry-instrumentation-genai-langchain` 1.3b0 with `opentelemetry-util-genai` 1.3b0,
  from opentelemetry-python-genai (**L3**). It registers an entry point for
  `opentelemetry-instrument`, so it runs zero-code as openai-python's L3 does.
- There is no L2: the vendor publishes nothing beyond LangSmith.

Sources: the PyPI pages of `langchain`, `langchain-openai`, `langsmith` and both OpenTelemetry
packages, docs.langchain.com/langsmith/trace-with-opentelemetry, and the source of the installed
`langsmith` (its OpenTelemetry client picks up an existing global tracer provider).

For pydantic-ai-python the research is dated 2026-12-08. The subject is `pydantic-ai-slim`
2.79.0 with its `openai` extra, the install its documentation gives for one provider without
superfluous packages (`pydantic-ai` is the same code with every provider). The driver runs
`Agent(OpenAIChatModel(...)).run_sync(...)` with the model setting `max_retries=0`, which turns
off the OpenAI client's two default retries, so a 429 is one request; Pydantic AI raises
`ModelHTTPError` (`ModelRateLimitError`) with status 429.

- Pydantic AI instruments itself on the OpenTelemetry API, off by default:
  `Agent.instrument_all(InstrumentationSettings(...))` turns it on (**L1**). Its `version`
  setting (default 5, 2 to 4 deprecated, 6 opt-in) chooses the format of message content, not a
  semantic conventions version; 6 only changes message roles, which no check reads, so no
  variant is measured.
- Pydantic's own Logfire SDK, `logfire` 6.2.0, is built on the OpenTelemetry SDK and has
  `logfire.instrument_pydantic_ai()` (**L2**). With `LOGFIRE_SEND_TO_LOGFIRE=false` and no
  token it needs no account and sends nothing to Logfire; it exports with the standard
  OpenTelemetry OTLP/HTTP exporters to `OTEL_EXPORTER_OTLP_ENDPOINT`. Its console output is
  turned off, which changes no telemetry. Logfire requires `opentelemetry-sdk <1.46`, so this
  subject's application pipeline is 1.45.3 in every layer instead of 1.46.1; Pydantic AI uses
  only the OpenTelemetry API.
- There is no L3: neither opentelemetry-python-genai nor opentelemetry-python-contrib has
  Pydantic AI instrumentation.

Sources: the PyPI pages of `pydantic-ai-slim` and `logfire`,
pydantic.dev/docs/ai/overview/install/#slim-install, pydantic.dev/docs/logfire/, the source of the
installed packages, and the instrumentation directories of both OpenTelemetry repositories.

For anthropic-python the research is dated 2026-12-08. The subject is `anthropic` 2.18.0
(2026-12-07), the official Anthropic Python SDK, calling the Anthropic Messages API, which the
mock speaks for it (ADR-0018). The driver makes one non-streamed `client.messages.create` with
`max_retries=0` and expects `RateLimitError` for chat.error. It uses the shared driver module.

- The SDK traces its own API calls on the OpenTelemetry API (`opentelemetry-api` is a
  dependency), **on by default**, through the global tracer provider: one CLIENT span per call,
  scope `com.anthropic.sdk.python`, named after the SDK method (`anthropic.messages.create`),
  with GenAI attributes (provider, operation, models, response id, input, output and cache token
  counts, `error.type`) and the stop reason as `anthropic.message.stop_reason`. It has no metrics
  or logs and propagates the trace context in each request. So **L0** already traces: the
  driver's SDK set-up, as an application's, is all it needs. Its options are environment
  variables: `ANTHROPIC_OPEN_TELEMETRY=false` turns it off,
  `ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=content` adds message content (default
  `metadata_only`), `..._MAX_CONTENT_BYTES` caps it, `ANTHROPIC_OPEN_TELEMETRY_PROPAGATION=false`
  stops propagation. `ANTHROPIC_LOG=debug` turns on stdlib debug logging (`anthropic`, `httpx2`).
  **L1** turns on content and debug logging. Tracing that ships in the SDK is not L2, as for
  LangSmith.
- There is no L2: Anthropic publishes no separate OpenTelemetry package for the SDK.
- The OpenTelemetry community's instrumentation is `opentelemetry-instrumentation-genai-anthropic`
  1.3b0 (2026-10-23) with `opentelemetry-util-genai` 1.3b0, from opentelemetry-python-genai
  (it left opentelemetry-python-contrib with the other GenAI instrumentations), supporting
  `anthropic` up to 2.x (**L3**), run zero-code like openai-python's L3. Its README says the
  SDK's built-in tracing on 2.x duplicates its spans, recommends the built-in tracing, and says
  to set `ANTHROPIC_OPEN_TELEMETRY=false` to keep the instrumentation instead. L3 is set up that
  way, as its documentation shows.

Sources: the PyPI pages of `anthropic`, `opentelemetry-instrumentation-genai-anthropic` and
`opentelemetry-util-genai`, the source of the installed wheels (`anthropic/_tracing.py`,
`anthropic/_utils/_logs.py`, the instrumentation's README), github.com/anthropics/anthropic-sdk-python
and github.com/open-telemetry/opentelemetry-python-genai. `opentelemetry-instrumentation-anthropic`
(OpenLLMetry, 0.63.1) is third-party (L4) and not measured.

For bedrock-python the research is dated 2026-12-08. The subject is `boto3` 1.44.20
(2026-12-07), the AWS SDK for Python, calling Amazon Bedrock Runtime's Converse API with
`amazon.nova-micro-v1:0`, which the mock speaks for it (ADR-0022). boto3 has no telemetry and no
telemetry option, so it has L0 and no L1. AWS's `aws-opentelemetry-distro` 0.24.0 is a
distribution of the OpenTelemetry project's packages, not instrumentation of its own, so there is
no L2. L3 is `opentelemetry-instrumentation-genai-bedrock` 1.3b0 from opentelemetry-python-genai;
the project's other Bedrock instrumentation, the extension in `opentelemetry-instrumentation-botocore`
0.67b1, is what the zero-code bundle installs and is measured as L3-auto. ADR-0022 has the
reasoning and the sources.

For gemini-python the research is dated 2026-12-08. The subject is `google-genai` 3.8.0
(2026-12-08), the Google GenAI SDK, calling the Gemini Developer API's generateContent with
`gemini-3.5-flash-lite`, which the mock speaks for it (ADR-0023). The SDK has no telemetry and
no telemetry option (L0, no L1), and Google publishes no instrumentation of its own (no L2). L3
is `opentelemetry-instrumentation-google-genai` 1.3b0 from opentelemetry-python-genai, whose
release declares google-genai below 3 and so declines the subject; it is measured as released,
and its driver goes ahead only for that declared conflict (ADR-0023). The zero-code bundle has
nothing for google-genai and is measured as L3-auto. ADR-0023 has the reasoning and the sources.

For azure-openai-python the research is dated 2026-12-09. The subject is `openai` 3.66.0
(2026-12-07), openai-python's SDK, with its `OpenAI` client on an Azure OpenAI resource's v1
endpoint (`<endpoint>/openai/v1/`, the resource key, the deployment `gpt-5-mini`), as Microsoft
Learn and the SDK's README set it up today, calling chat completions, which the mock speaks for
it with Azure's additions (ADR-0025). Its native layers are openai-python's (L0, and L1 with
`OPENAI_LOG=debug`). Microsoft publishes nothing that instruments chat completions on the OpenAI
client (no L2): `azure-core-tracing-opentelemetry` traces azure-core clients only, and the
tracing of `azure-ai-projects` covers Foundry agents and the Responses API of a Foundry project's
clients. L3, L3-auto and OBI are openai-python's. ADR-0025 has the reasoning and the sources.

**L4 known, not measured.** Third-party instrumentation exists for both frameworks, from
observability projects and vendors other than the frameworks' own. ADR-0009 lists L4 in the
catalogue and never runs it; the catalogue has no field for it yet, so nothing is listed. L4
results would need their own decision on neutrality (ADR-0007) before any is measured.

### What the layers mean for an SDK without telemetry

The application's telemetry pipeline is the OpenTelemetry SDK with a tracer, meter and logger
provider, OTLP/HTTP exporters to `OTEL_EXPORTER_OTLP_ENDPOINT` and a fixed `service.name`. Its
packages are in every lock but not in the layer's packages. At exit the driver calls
`force_flush` then `shutdown` on each provider; a failed export or flush makes it exit non-zero.

- **L0** is the subject with default settings and nothing else. The driver sets up the SDK, as
  an application would, so if the subject emitted through the OpenTelemetry API it would be
  captured. The `openai` SDK does not, so L0 emits nothing and every check is `missing`. That is
  the result, not a gap in the harness.
- **L1** is the subject with its own telemetry options at maximum, the SDK set up as in L0. For
  `openai` that is `OPENAI_LOG=debug`, which logs each request through the standard library
  logger `openai` to stderr. Nothing reaches OpenTelemetry, so L1 scores like L0; it is measured
  because "everything the SDK offers, turned on" is a result people need.
- **L3** is L0 plus the OpenTelemetry community's instrumentation, set up the way its
  documentation shows, with its default settings. Where it documents a zero-code path that runs
  cleanly in the sandbox, that is the one measured, so the SDK set-up is the distro's, not the
  driver's; otherwise its manual set-up. For openai-python that is
  `opentelemetry-instrumentation-genai-openai` run under `opentelemetry-instrument` from
  `opentelemetry-distro`, configured through the layer: OTLP/HTTP (the distro defaults to gRPC),
  the driver's service name, and message content capture `no_content`, its default. The driver
  does not set up the SDK in L3. It checks that the distro installed SDK providers and that the
  instrumentation is active, records errors the SDK and exporters log (its own exporter wrappers
  are not in the distro's pipeline), and flushes and shuts down as in the other layers. The
  instrumentation always follows the newest conventions it implements and has no opt-in setting,
  so there is no variant to measure.

### What the layers mean for a framework

A framework's L0 is the same as an SDK's: the framework with default settings and the
application's OpenTelemetry SDK set up by the driver. Neither framework emits anything at L0.
Its L1 turns on the telemetry the framework itself has, on that same SDK; its L2 and L3 add the
vendor's or the community's package, set up as their documentation shows. Every driver checks
that the layer's telemetry is in place before it runs the scenario (exit 3 otherwise): LangSmith
tracing on, in OpenTelemetry-only mode, with its exporter created; the opentelemetry-instrument
providers and the LangChain instrumentor; Pydantic AI's instrumentation settings on every agent;
Logfire not sending to Logfire. LangSmith hands runs to OpenTelemetry from a background thread,
so the driver waits for it (`wait_for_all_tracers`) before flushing; errors LangSmith or Logfire
log while exporting count as failed exports.

A framework may emit more than the model call: Pydantic AI emits an `invoke_agent` span around
the `chat` span. The rubric's call span is a span with a model marker whose
`gen_ai.operation.name`, if any, is the scenario's, so agent spans do not count for `span.*`
checks. Attribute checks (`call.*`, `usage.*`, `error.type`) first read every span, so a
framework that put a call attribute only on an agent or chain span would have passed a check the
rubric describes as "on the call span". The scorer now reads attribute checks on call spans
only, the same spans the `span.*` checks use; an attribute found only on another span is `fail`
with the note "present only on non-call span <name>", not `missing`. This is a scorer fix within
rubric version 1 (ADR-0015), not a new rubric version.
Rescoring the committed evidence of all 27 results with the fixed scorer gave identical results
(Pydantic AI's `invoke_agent` span has no model marker and reports usage as
`gen_ai.aggregated_usage.*`, so no check had passed on an agent span alone).

### The driver and the wiring

The runner tells the subject what to do through reserved variables next to the existing wiring:
`CANITRACE_SCENARIO`, `CANITRACE_SCENARIO_VERSION` and `CANITRACE_REQUEST_MODEL` (from the
scenario's truth). The layer is baked into the image as `CANITRACE_LAYER`. For openai-python,
`launch.sh` starts the driver with `python -I -B`, and in L3 under `opentelemetry-instrument`
with `python -P -B`: zero-code works through a `sitecustomize` module on `PYTHONPATH`, which
isolated mode ignores, so L3 keeps only the part of `-I` that leaves the script's directory off
`sys.path`. The openai-python
driver makes one chat completion with `max_retries=0`, so a 429 is one request, matching the
scenario's `calls`. For `chat.error` it expects `RateLimitError` and exits 0; any other outcome
exits non-zero. It prints facts the mock served on stdout, never message content.

The framework drivers share their pipeline, exit codes and flush in
`subjects/_shared/python/canitrace_driver.py`, installed into the image's site-packages (the
drivers run isolated, so neither their directory nor `PYTHONPATH` is on `sys.path`). Each driver
keeps what is its own: the layers' set-up and checks, and the calls. The openai-python driver
predates it and keeps its own copy, so its published results still name the image they were
measured with; it moves to the shared module when it is next measured.

### Measuring

`python -m canitrace.measure --subject ID --layer L --scenario S --repeats N --out DIR` (N
defaults to 3):

1. builds the layer's image unless one with its content tag exists. The tag is a digest of the
   pinned base image, the layer and every file in the subject directory; the image carries
   `canitrace.role`, `canitrace.subject`, `canitrace.layer` and `canitrace.inputs_sha256`
   labels. Network access is needed during the build only.
2. runs N repeats through the runner, as one spec with `repeat.index` 0..N-1 and one harness
   stamp, into `DIR/<subject>/<layer>/<scenario>.v<version>/<run_id>/`. An existing measurement
   directory is never overwritten.
3. refuses to score when a run did not go as scripted: the subject timed out or exited non-zero,
   the mock journal has an unscripted request or a different number of calls, a file no longer
   matches its evidence index, or the mock journal differs between repeats. The journal has no
   timestamps, so it must be byte-identical; a difference means the subject behaved differently.
   The evidence stays on disk for inspection.
4. scores the repeats with `scoring.score` (`Repeat.from_otlp` on each run's traces and metrics,
   the declared not-applicable checks) and writes `result.json`, validated and canonical, and
   `summary.json` next to the runs.

`summary.json` is informational and not a versioned document: the result digest, run ids, image
and lock digests, the journal digest, the OTLP digests per repeat, the flaky checks, the outcome
table, and the OTLP fields that vary between repeats. Those are found by flattening each export
(attribute lists keyed by attribute name, other lists by position) and generalising indices, for
example `resourceSpans[].scopeSpans[].spans[].traceId`. The evidence is never normalised; scoring
must be stable without it.

For openai-python the varying fields are span, log and metric timestamps, trace and span ids
(also in log records and metric exemplars), the OpenTelemetry SDK's random
`service.instance.id`, and the values of the duration histogram (sum, min, max, exemplar values).
langchain-python's L1 also varies in `gen_ai.completion`, the run's output as content, which
embeds LangChain's per-run message id. pydantic-ai-python also varies in its per-run UUIDv7 ids
(`gen_ai.agent.call.id`, `gen_ai.conversation.id`). The docker tests fail if anything else varies.

### Tests

Unit tests cover catalogue loading and every validation rule, and the orchestration with a fake
runner and a fake image builder: layout, repeat specs, the refusals above, flaky repeats,
not-applicable checks, varying fields and the CLI. Docker-marked tests measure openai-python at
L0, L1 and L3 on all three scenarios with two repeats, validate each result, require no flaky checks
and no unexpected variation, and compare the outcomes with a small golden table
(`tests/fixtures/golden/measure/openai-python.json`, check to capability and conformance
outcome), never with digests. `CANITRACE_UPDATE_GOLDEN=1` rewrites it after a reviewed change. The
framework subjects have the same tests, one golden each, plus checks that L0 exports nothing and
that each instrumented layer's spans come from its own instrumentation scope. The CI `sandbox`
job runs them.

### Deferred

- **F6, storage**: results and evidence stay in the output directory; uploading, indexing and
  keeping subject images by digest come with F6. The repeat count and the flaky gate before
  publication are decided there.
- **F7, the site**: rendering outcome tables.
- **More subjects and layers**: L2 for SDKs that have it, other languages, and layer variants
  for instrumentation with a setting worth measuring both ways.
- **Research in the catalogue**: a schema field for the research date and sources, shown on the
  site, instead of comments.
- **Lock updates**: Dependabot does not read these locks; reviewed updates come with F8.

## Consequences

- Adding a subject is data plus a driver, reviewed like the rubric; the loader refuses an entry
  whose locks and declarations disagree.
- A measurement is one command; its evidence and result sit together and say what ran.
- Each measurement costs N sandbox runs (a few seconds each) plus an image build the first time.
  The docker tests took about 90 seconds locally with cached images for openai-python alone; with
  the two framework subjects the whole docker suite takes about 6 minutes locally (frameworks
  about 4), more in CI where every image is built cold. Every subject's tests are parametrized
  with `subject` and measure it only when a test asks for it, so CI runs one job per subject
  (`--subject`, ADR-0012) and the wall-clock time stays that of the slowest subject.
- A broken instrumentation install is a finding in itself, and a subject that cannot run
  produces no result rather than a misleading one.
- Layers follow what exists, so a subject's layers change when the ecosystem does; redoing the
  research is part of keeping a subject current.

### Known flaky outcomes

A check whose outcome varies between measurements because of a reported upstream bug is listed in
`tests/known_flaky.py` with its allowed outcomes and the upstream report. The golden comparisons
accept any allowed outcome for it, and nothing else; the committed result keeps what was measured,
`flaky` included, so the site shows it. An entry is removed once the fix is released and
measured. The first entry: LangSmith's OTel export (langchain-python L1) can leave the error span
of chat.error with status OK when the span's start and end are exported in separate batches
(langchain-ai/langsmith-python#147, open).

## Amendment, 2026-12-09: Node.js subjects

ADR-0026 adds the runtime `node` and its first subject, anthropic-node. Where this record says
Python, it now says "the runtime's":

- A subject's Dockerfile takes its runtime's build argument (`PYTHON_IMAGE` or `NODE_IMAGE`)
  and `LAYER`. Shared code lives in `subjects/_shared/<runtime>/`, not `<language>/` (the same
  directory for every Python subject).
- A Node.js layer's lock is npm's `package-lock.json` next to its `package.json`, installed with
  `npm ci --ignore-scripts`; the loader checks integrity hashes, and L0's pins by install path.
  `tools/refresh_locks.py` refreshes both formats; for npm, L0 is resolved afresh and the other
  layers start from L0's new lock.
- For anthropic-node the research is dated 2026-12-09: `@anthropic-ai/sdk` 1.18.0 with its own
  tracing (L0, L1 with content and debug logging), no L2,
  `@opentelemetry/instrumentation-anthropic` 0.3.1 as released, which declines the SDK (L3, the
  SDK's tracing left on), `@opentelemetry/auto-instrumentations-node` 0.84.1 (L3-auto) and OBI.
  ADR-0026 has the reasoning and the sources.
- For bedrock-node the research is dated 2026-12-10: `@aws-sdk/client-bedrock-runtime` 3.1188.0
  calling Converse, as bedrock-python. No telemetry and no option (L0, no L1); AWS Distro for
  OpenTelemetry JavaScript is a distribution of the project's packages (no L2);
  `@opentelemetry/instrumentation-aws-sdk` 0.81.1 with its Bedrock Runtime extension (L3),
  `@opentelemetry/auto-instrumentations-node` 0.84.1 (L3-auto) and OBI. ADR-0026's 2026-12-10
  amendment has the reasoning and the sources.
- For vercel-ai-node the research is dated 2026-12-10: `ai` 7.1.4 with `@ai-sdk/openai`
  4.0.133, whose OpenTelemetry code is the vendor's separate package `@ai-sdk/otel` 1.0.194: L0
  emits nothing, no L1 (no native option makes telemetry without adding a package), L2 is
  `@ai-sdk/otel`, no L3, L3-auto and OBI. ADR-0028 has the reasoning and the sources.
- For openai-node the research is dated 2026-12-10: `openai` 7.72.0, the official SDK, calling
  Chat Completions as openai-python. No OpenTelemetry code (L0), its debug log only (L1), no L2,
  `@opentelemetry/instrumentation-openai` 0.24.1 as released, which supports `openai` below 7 and
  declines the SDK (L3), `@opentelemetry/auto-instrumentations-node` 0.84.1 (L3-auto, with the
  same declining instrumentation) and OBI. ADR-0026's second 2026-12-10 amendment has the
  reasoning and the sources.

## Amendment, 2026-12-16: several cases at once, and a measure workflow

A full re-measure is every layer of every subject on every scenario it runs, each with its
repeats, one after the other: about an hour on one machine. Two changes make it shorter without
changing what a measurement is.

**`--jobs`.** `python -m canitrace.measure` takes `--subject` more than once, or `--all` for the
whole catalogue; without `--layer` a subject is measured on every layer it has, without
`--scenario` on every scenario it runs (a requested one it lacks or skips is named on stderr and
left out). `--jobs N` (default 1, capped at 4) measures N cases at once, a case being one subject,
layer and scenario with its repeats, which stay in order. Cases are planned in one order (subjects
as given or sorted, layers L0 to OBI, scenarios as the subject lists them), and one JSON summary
per case is printed in that order whatever finishes first; the measurement directories and their
results are what a serial run writes. The exit code is 1 if any case failed; the others still run.

What runs at once could share, and how it is kept apart (`canitrace.measure.parallel`):

- Networks and containers are named after each run's own UUID, each run has its own mock and
  collector on its own internal network, and the policy refuses `--publish`: there is no host
  port to collide on. Output goes to each case's own directory, temporary files to fresh
  temporary directories. Cases run as threads of one process, so the leftover sweep before each
  run (ADR-0012) sees their owner alive and never removes another case's sandbox.
- Images are shared: a subject image by the cases of its subject and layer (and OBI's by L0's),
  the mock, collector and OBI images by all. Building or pulling holds a lock per tag, so one
  case makes an image and the others find it.
- OBI runs with eBPF capabilities in the subject's PID namespace, not the host's, but its probes
  are kernel-wide and its readiness is timed; OBI cases run one at a time, next to cases of other
  layers, and are started first because they cannot overlap.
- A signal reaches only the main thread, and docker commands run in their own session. On Ctrl-C
  or SIGTERM no further case starts, every running docker command is killed, commands that would
  create or start something are refused, and each running case removes its sandbox as before.

With one job everything runs in the calling thread exactly as before.

**The `measure` workflow** (`.github/workflows/measure.yml`, manual only). Inputs: subject ids
(empty for all) and repeats (default 3). One job per subject, listed from the catalogue, measures
every layer and scenario on `ubuntu-24.04` with `--jobs 2`, OBI included: the hosted runners run
eBPF, as the `sandbox` jobs of the ci workflow show every day. Each job adds what it measured to a
results tree with `results add`, which verifies, privacy-scans and packs each repeat's evidence
into a bundle on the runner, and updates the subject's golden from the summaries (`python -m
tools.measured_goldens`, as `CANITRACE_UPDATE_GOLDEN=1` does). A last job merges the jobs'
artifacts into one, `measured`, laid out like the checkout: `results/<subject>/...`,
`tests/fixtures/golden/measure/<subject>.json` and `evidence-store/<digest>.tar.gz`, checked with
`results check --evidence`. Artifacts are kept 14 days. A full pass (308 cases, 924 runs) is about
35 MB: some 31 MB of bundles at ADR-0024's 34 KB a run, and under 4 MB of results.

The workflow has `contents: read` and no secret: measuring talks only to the harness's mocks with
dummy keys (ADR-0006), and it never uploads evidence, which stays a maintainer's step (ADR-0024).
The loop is: run the workflow, then locally

    gh run download <run-id> --name measured --dir measured
    uv run python -m tools.apply_measured measured

which refuses the artifact unless every entry loads and every repeat's bundle verifies against
its result, then replaces the measured entries in `results/`, copies the goldens and puts the
bundles into the local store, `evidence-store/`, and runs `python -m canitrace.evidence upload`
(`--dry-run` to see what it would upload, `--no-upload` to only place the files). Then the diff is
reviewed and goes into a pull request as any other measurement.
