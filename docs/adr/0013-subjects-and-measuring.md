# ADR-0013: Subjects and measuring

- Status: accepted
- Date: 2026-12-07

## Context

ADR-0009 to ADR-0012 give us the vocabulary, the documents, the rubric, the mock and the sealed
runner. Nothing yet says how a real SDK becomes a subject, what each layer installs and turns on,
how repeats are run and compared, or where a result is written. The first subject is the official
OpenAI Python SDK (`openai` on PyPI), measured at L0, L1 and L3.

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

### Choosing what each layer installs

What a layer installs is chosen by dated research into what exists for the subject on that date,
never from memory: its native options (L0, L1), first-class instrumentation from its vendor
(L2), and instrumentation from the OpenTelemetry community (L3). Each subject records the date
and the sources of that research in its `subject.toml`. A layer nothing exists for is left out.
Deprecated or frozen packages are not measured, even when they still install: a result for them
would describe software nobody should start using. When the research is redone and a package is
replaced, the subject's results for that layer are measured again and replace the old ones.

For openai-python the research is dated 2026-12-07. `openai` 3.65.0 emits no OpenTelemetry
signal and has no vendor instrumentation, so it has no L2. Its only telemetry option is debug
logging through the standard library (L1). The OpenTelemetry community's instrumentation is
`opentelemetry-instrumentation-genai-openai` 1.3b0 from opentelemetry-python-genai, which
continues the frozen `opentelemetry-instrumentation-openai-v2` (L3). Sources: the PyPI pages of
both packages and their repositories, github.com/openai/openai-python and
github.com/open-telemetry/opentelemetry-python-genai.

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
L0, L1 and L3 on all three scenarios with two repeats, validate each result, require no flaky checks
and no unexpected variation, and compare the outcomes with a small golden table
(`tests/fixtures/golden/measure/openai-python.json`, check to capability and conformance
outcome), never with digests. `CANITRACE_UPDATE_GOLDEN=1` rewrites it after a reviewed change. The
CI `sandbox` job runs them.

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
  The docker tests take about 90 seconds locally with cached images.
- A broken instrumentation install is a finding in itself, and a subject that cannot run
  produces no result rather than a misleading one.
- Layers follow what exists, so a subject's layers change when the ecosystem does; redoing the
  research is part of keeping a subject current.
