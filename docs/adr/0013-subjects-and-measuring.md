# ADR-0013: Subjects and measuring

- Status: accepted
- Date: 2026-12-07

## Context

ADR-0009 to ADR-0012 give us the vocabulary, the documents, the rubric, the mock and the sealed
runner. Nothing yet says how a real SDK becomes a subject, what each layer installs and turns on,
how repeats are run and compared, or where a result is written. The first subject is the official
OpenAI Python SDK (`openai` on PyPI), measured at L0 and L3.

## Decision

### The catalogue

Each subject is a directory `subjects/<id>/` at the top of the repository:

- `subject.toml`, a `canitrace.subject/1` document: id, title, language, package (ecosystem, name,
  version), runtime (its name and the key of its pinned image in `runner/images.json`), the lock
  format, the scenarios its driver can run, its layers and its declared `not_applicable` checks.
  Each layer has a description, the packages it adds, its configuration (environment variables)
  and its lock file.
- a `Dockerfile`, `FROM` the pinned runtime image, taking `PYTHON_IMAGE` and `LAYER`;
- a driver that runs one scenario;
- per layer, `<layer>/requirements.in` and the lock `<layer>/requirements.txt`.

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

### What the layers mean for an SDK without telemetry

Every layer's driver sets up the OpenTelemetry SDK the same way, as an application would: a
tracer, meter and logger provider with OTLP/HTTP exporters to `OTEL_EXPORTER_OTLP_ENDPOINT`, a
fixed `service.name`, and at exit `force_flush` then `shutdown` of each provider. An export that
fails makes the driver exit non-zero. These packages are the application's telemetry pipeline,
not instrumentation, so they are in the lock but not in the layer's packages.

- **L0** is the subject with default settings and nothing else. If the subject emitted through
  the OpenTelemetry API, it would be captured. The `openai` SDK does not, so L0 emits nothing and
  every check is `missing`. That is the result, not a gap in the harness.
- **L3** is L0 plus the OpenTelemetry project's instrumentation, set up as its documentation
  shows, with its default settings and message content capture off. For openai-python that is
  `opentelemetry-instrumentation-openai-v2` (from opentelemetry-python-contrib) with
  `OpenAIInstrumentor().instrument()`. Its defaults follow semantic conventions 1.30.0; opting in
  to newer conventions (`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`) is a setting,
  and measuring both would need layer variants, which are deferred.

  Installed as published, the instrumentation does not import with `openai` 3: it imports
  `httpx`, which it does not declare and which `openai` 3 no longer depends on (it moved to
  `httpx2`), and its open-ended requirement on `opentelemetry-util-genai` resolves to a 1.x
  release that no longer has a module it imports. The L3 lock therefore pins
  `opentelemetry-util-genai` 0.4b0 (released with the instrumentation) and adds `httpx`. Both
  are layer packages, so every result names them.

### The driver and the wiring

The runner tells the subject what to do through reserved variables next to the existing wiring:
`CANITRACE_SCENARIO`, `CANITRACE_SCENARIO_VERSION` and `CANITRACE_REQUEST_MODEL` (from the
scenario's truth). The layer is baked into the image as `CANITRACE_LAYER`. The openai-python
driver makes one chat completion with `max_retries=0`, so a 429 is one request, matching the
scenario's `calls`. For `chat.error` it expects `RateLimitError` and exits 0; any other outcome
exits non-zero. It prints facts the mock served on stdout, never message content.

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
The docker tests fail if anything else varies.

### Tests

Unit tests cover catalogue loading and every validation rule, and the orchestration with a fake
runner and a fake image builder: layout, repeat specs, the refusals above, flaky repeats,
not-applicable checks, varying fields and the CLI. Docker-marked tests measure openai-python at
L0 and L3 on all three scenarios with two repeats, validate each result, require no flaky checks
and no unexpected variation, and compare the outcomes with a small golden table
(`tests/fixtures/golden/measure/openai-python.json`, check to capability and conformance
outcome), never with digests. `CANITRACE_UPDATE_GOLDEN=1` rewrites it after a reviewed change. The
CI `sandbox` job runs them.

### Deferred

- **F6, storage**: results and evidence stay in the output directory; uploading, indexing and
  keeping subject images by digest come with F6. The repeat count and the flaky gate before
  publication are decided there.
- **F7, the site**: rendering outcome tables.
- **More subjects and layers**: L1 and L2 for SDKs that have them, other languages, and layer
  variants (for example the L3 semantic-conventions opt-in).
- **Lock updates**: Dependabot does not read these locks; reviewed updates come with F8.

## Consequences

- Adding a subject is data plus a driver, reviewed like the rubric; the loader refuses an entry
  whose locks and declarations disagree.
- A measurement is one command; its evidence and result sit together and say what ran.
- Each measurement costs N sandbox runs (a few seconds each) plus an image build the first time.
  The docker tests take about 90 seconds locally with cached images.
- A broken instrumentation install is a finding in itself; the catalogue records how it was made
  to run, and a subject that cannot run produces no result rather than a misleading one.
