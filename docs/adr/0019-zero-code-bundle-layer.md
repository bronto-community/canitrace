# ADR-0019: L3-auto, the OpenTelemetry zero-code bundle as shipped

- Status: accepted
- Date: 2026-12-08
- Amends: ADR-0009 (Vocabulary, Layer), ADR-0013 (Choosing what each layer installs)

## Context

L3 measures one OpenTelemetry project instrumentation package, chosen by research and installed
on purpose (ADR-0013). Many people never choose one: they turn on OpenTelemetry's zero-code
path for Python, which the project documents as

    pip install opentelemetry-distro opentelemetry-exporter-otlp
    opentelemetry-bootstrap -a install
    opentelemetry-instrument python app.py

`opentelemetry-bootstrap` looks at the installed packages and installs the instrumentations its
table (`bootstrap_gen.py`, shipped in `opentelemetry-instrumentation`) maps them to, plus a fixed
set of defaults. Their question is "if I flip OpenTelemetry's one switch, do I get GenAI
telemetry for this SDK?". L3 does not answer it: the bundle may install a different package
(for OpenAI the deprecated `opentelemetry-instrumentation-openai-v2`, not
`opentelemetry-instrumentation-genai-openai`), or nothing.

Facts, checked on 2026-12-08 against the published wheels and by running bootstrap:

- `opentelemetry-distro` and `opentelemetry-instrumentation` 0.67b1 (2026-12-04) pair with the
  SDK 1.46.1, 0.66b3 with 1.45.3 (each contrib release pins its semantic conventions package,
  which the SDK pins too). The GenAI rows of the 0.67b1 table: `openai >= 1.26.0, < 3` to
  `opentelemetry-instrumentation-openai-v2` (unpinned, 2.4b0 is the newest, frozen),
  `google-cloud-aiplatform` to vertexai, and `botocore` to botocore (Bedrock). Nothing for
  Anthropic, LangChain or Pydantic AI. 0.66b3 maps `openai >= 1.26.0` without the cap.
- bootstrap's version check never skips a library: `_is_installed` tests
  `not req.specifier.filter(version)`, and `filter` returns a generator, which is always true.
  So openai 3.65.0 gets openai-v2 despite the `< 3` cap.
- The OpenTelemetry Operator 0.165.0 (2026-12-03) ships its own Python bundle,
  `autoinstrumentation/python/requirements.txt`: distro 0.66b3, the OTLP/HTTP exporter 1.45.3
  and about 50 instrumentations, none for GenAI except botocore, installed with
  `pip install --target` into a directory that is put first on `PYTHONPATH` of the application,
  built on Python 3.15.

## Decision

### The layer

A new layer, **`L3-auto`**: the OpenTelemetry project's zero-code bundle for the subject's
language exactly as shipped, nothing added or removed by hand. It sits beside L3 (the id sorts
after it, so the site lists it next to L3) and changes nothing about L3. The schemas of subject,
run manifest and result (all still drafts, ADR-0009) accept it; the site describes it as
"OpenTelemetry zero-code bundle (opentelemetry-bootstrap), as shipped". It is not a native layer,
so its packages are declared like L2 and L3's.

ADR-0013's rule that deprecated or frozen packages are not measured does not apply to L3-auto:
what the bundle installs is the thing measured, deprecated packages included. That is the point
of the layer: it shows what people get, not what they should pick.

### Python: bootstrap, locked

Subject images are built from hashed locks (ADR-0008, ADR-0013); `bootstrap -a install` runs
unpinned pip inside the build. So the list is taken once, when the layer is researched, and
locked:

1. `tools/bootstrap_requirements.py <subject>` starts the pinned Python image (network on, as an
   image build), installs L0's lock by hash, then `opentelemetry-distro` and
   `opentelemetry-exporter-otlp` constrained to L0's pins, and runs
   `opentelemetry-bootstrap -a requirements`. The distro is the release paired with L0's SDK
   (L0's `opentelemetry-semantic-conventions` pin): every layer keeps L0's pins (ADR-0013), and
   pip would otherwise move the SDK. Today that is 0.67b1, and 0.66b3 for pydantic-ai-python,
   whose SDK is held at 1.45.3 for Logfire.
2. It writes `<subject>/L3-auto/requirements.in`: L0, the distro and exporter pins, a marker
   line, then bootstrap's output verbatim (unpinned lines such as openai-v2 included).
3. The lock is compiled from it with the usual `uv pip compile` command, so unpinned lines
   resolve to the newest compatible release, as pip would; the declared packages are the distro,
   the exporter and every package bootstrap listed.

Tests keep it honest: unit tests check that each file is exactly what the tool renders for L0's
pins (nothing outside bootstrap's section) and that the declared packages are that set; a docker
test runs `opentelemetry-bootstrap -a requirements` offline inside the built image and requires
the same list, so the locked image installs what bootstrap would.

The driver runs under `opentelemetry-instrument` as in L3. Its configuration is L3's OTLP
wiring and nothing else: `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` (the distro defaults to
gRPC; the sandbox's endpoint is OTLP/HTTP) and the driver's service name. Subject settings L3
uses (`ANTHROPIC_OPEN_TELEMETRY=false`, content capture) are not set. The driver checks only that
the distro installed SDK providers: which instrumentations the bundle activates is the result,
so none is required, and one that fails to load is a finding, not a set-up error.

### The Operator's bundle: proposed, not measured

Measuring the Operator's package set faithfully means installing it with `--target` into its own
directory ahead of the application on `PYTHONPATH`, at its own SDK version (1.45.3, where three
subjects pin 1.46.1). That breaks the catalogue rule that a layer keeps L0's pins, needs a second
install path in the Dockerfiles and the operator's injected environment, and the Operator builds
it for Python 3.15 while the subjects run 3.14. Its list has no GenAI instrumentation for any
subject in the catalogue. It is left out; if it is wanted, it becomes its own layer id with a
catalogue rule for an isolated install directory.

### Results on 2026-12-08 (chat.basic)

- openai-python: bootstrap installs openai-v2 2.4b0, but it imports `httpx`, which openai 3
  replaced with `httpx2`; the distro skips the `ModuleNotFoundError` at debug level. Only an
  httpx client span: every check `missing`.
- langchain-python: openai-v2 is installed (openai is a dependency) and `httpx` is present, but
  openai-v2 2.4b0 imports `opentelemetry.util.genai.instruments`, which util-genai 1.x (resolved,
  as its requirement has no upper bound) no longer has. Skipped the same way: all `missing`.
- pydantic-ai-python: as openai-python (no `httpx`): all `missing`.
- anthropic-python: nothing in the bundle for anthropic; the SDK's own tracing is on by default
  and uses the distro's provider, so L3-auto scores as L0.

## Consequences

- Each Python subject gets a fourth layer, measured like the others: one more image and three
  more results per subject.
- The bundle's list is a research input like any other: redo it with the tool when the distro or
  L0 moves, recompile the lock, update the declared packages, and measure again.
- A bundle that installs an instrumentation which silently does not load shows up as missing
  telemetry, which is what its users see.
- Other languages need their own definition of "the bundle" (for example the Node.js
  auto-instrumentations meta-package) when they arrive.

## Amendment, 2026-12-09: Node.js's bundle

For Node.js the zero-code bundle is `@opentelemetry/auto-instrumentations-node`, one npm package
pinned by the layer's lock: nothing is generated, so `tools/bootstrap_requirements.py` and its
image test are for Python subjects only. It is started as opentelemetry-js documents it for ES
modules, with `--experimental-loader=@opentelemetry/instrumentation/hook.mjs --import
@opentelemetry/auto-instrumentations-node/register`, configured by `OTEL_*` variables only
(ADR-0026).
