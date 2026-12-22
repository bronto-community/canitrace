# canitrace

**Can I Trace?** You call a model through an AI SDK or an agent framework. What OpenTelemetry
telemetry do you get from it as it is, what does each extra package add, and is what you get
correct?

canitrace answers that by measurement. It runs each SDK or framework (a *subject*) against a
scripted mock of the provider's API inside a sealed Docker sandbox, captures everything that
leaves the process, and scores it against what the mock knows really happened: the model, the
token counts, the finish reason, the error, the tool calls. Results, the evidence behind them and
the rules used to score them are all in this repository or attached to its releases.

> **Status: pre-1.0.** Results are scored with rubric v2, which targets the GenAI semantic
> conventions v0.1.0 and also reads 1.41.0. Format version 1 (the document schemas and
> `api/v1/`) is frozen as of 2026-12-22: public fields keep their name, type and meaning, and
> only optional fields and new values in the open lists are added (ADR-0034, ADR-0037).

## Layers

Each subject is measured once per *layer*, a way of getting telemetry out of it:

| Layer     | What is measured                                                                       |
| --------- | -------------------------------------------------------------------------------------- |
| `L0`      | The SDK with default settings. An OpenTelemetry SDK with OTLP export is set up, as an application would. |
| `L1`      | The SDK with all of its own telemetry options turned on.                               |
| `L2`      | An instrumentation package published by the subject's own vendor.                     |
| `L3`      | An OpenTelemetry project instrumentation package, set up as its documentation says.   |
| `L3-auto` | The OpenTelemetry zero-code bundle exactly as shipped, deprecated packages included.  |
| `OBI`     | L0 with OpenTelemetry eBPF Instrumentation in a sidecar, nothing added to the process. |

A layer is measured only when something exists for it today. What each layer installs is chosen
by dated research and recorded, with sources, in the comments of the subject's `subject.toml`.
Third-party instrumentation (L4 in the ADRs) is listed in research notes but not measured.

## What a result looks like

Every check in the rubric is scored on two axes:

- **capability**: is the information there and correct, under any name;
- **conformance**: is it there under the semantic-convention name and type (only for checks the
  conventions back).

Each outcome is `pass`, `fail` (present but wrong), `missing`, `flaky` (repeats disagree),
`error` or `not_applicable` (declared and reviewed per subject, never inferred).

For example, the OpenAI Python SDK (`openai-python`), summed over its four scenarios
(`chat.basic`, `chat.cached`, `chat.error`, `tool.call`), from the committed results of 2026-12-21:

| Layer     | What it adds                                          | Capability | Conformance |
| --------- | ----------------------------------------------------- | ---------: | ----------: |
| `L0`      | nothing                                               |    0 of 65 |     0 of 45 |
| `L1`      | `OPENAI_LOG=debug` (stderr logging, no OpenTelemetry) |    0 of 65 |     0 of 45 |
| `L3`      | `opentelemetry-instrumentation-genai-openai` 1.3b0    |   73 of 73 |    45 of 45 |
| `L3-auto` | zero-code bundle, with the frozen `openai-v2` package |   12 of 73 |     0 of 45 |
| `OBI`     | eBPF sidecar, `otel/ebpf-instrument` v1.0.1           |   69 of 73 |    45 of 45 |

The totals differ between layers because a duplicate-telemetry check with nothing to count is not
scored.

Each subject gets a **verdict**: the layer with the best telemetry. Only layers measured on every
scenario of the subject are compared. The most capability passes wins; a tie goes to more
conformance passes, then to the layer earlier in the order `L0`, `L1`, `L2`, `L3`, `L3-auto`,
`OBI` (native first, since it adds nothing to install). Here the verdict is `L3`, decided on capability, and flagged as a
pre-release because its packages are betas. A verdict covers telemetry only: not overhead, not
maintenance, not layers used together. The full rule is in
[ADR-0020](docs/adr/0020-verdict.md).

## How measuring works

```mermaid
flowchart LR
    subgraph sandbox["One run: internal Docker network, no route out"]
        subject["subject container<br/>SDK + layer + driver"]
        mock["mock model<br/>scripted scenario"]
        collector["OpenTelemetry Collector<br/>OTLP to files"]
        obi["OBI sidecar<br/>(OBI layer only)"]
        subject -- "API calls" --> mock
        subject -- "OTLP/HTTP" --> collector
        obi -. "observes" .-> subject
    end
    sandbox --> evidence["evidence<br/>manifest, OTLP, mock journal,<br/>stdout/stderr, file changes, lock"]
    evidence --> scorer["scorer<br/>rubric + scenario truth"]
    scorer --> result["result.json"]
    result --> site["static site, api/v1,<br/>llms.txt, instrument.md"]
    evidence --> release["evidence bundle<br/>(GitHub release asset)"]
```

1. **Build.** The subject's image is built from a pinned runtime image and a hashed lock file per
   layer. Every layer keeps L0's versions and only adds its own packages.
2. **Run.** The subject, the mock and a collector share an internal network. The subject runs as
   non-root with a read-only file system and no capabilities. Its API key is a dummy; the mock
   answers every call. Each scenario runs several times (three by default).
3. **Capture.** The run directory holds the manifest (every input, with digests), OTLP traces,
   metrics and logs, the mock's journal of requests, console output and a file system diff. An
   empty file is evidence too: "nothing emitted" is a finding.
4. **Score.** The scorer reads only stored evidence, the rubric version and the scenario's truth.
   Scoring is a pure function of those, so a result can be recomputed at any time.

Five provider APIs are mocked: OpenAI Chat Completions, Azure OpenAI, Anthropic Messages, Amazon
Bedrock Converse and Gemini generateContent. Scenarios live in
[`src/canitrace/scenarios/`](src/canitrace/scenarios/) and the rubric in
[`src/canitrace/rubrics/v2.toml`](src/canitrace/rubrics/v2.toml).

## Subjects

Python, Node.js and Java subjects, each in [`subjects/<id>/`](subjects/):

`anthropic-node`, `anthropic-python`, `azure-openai-python`, `bedrock-java`, `bedrock-node`,
`bedrock-python`, `gemini-python`, `langchain-python`, `langgraph-python`, `openai-java`,
`openai-node`, `openai-python`, `pydantic-ai-python`, `spring-ai-java`, `vercel-ai-node`.

Their committed results are in [`results/<id>/<layer>/<scenario>.v<N>/`](results/).

## Measure a subject locally

You need:

- a git checkout of this repository (each run records the harness commit);
- [uv](https://docs.astral.sh/uv/) 0.13 or later (it installs Python 3.13 if needed);
- Docker with BuildKit (Docker Desktop, or Docker Engine on Linux). Image builds need the network;
  the runs themselves do not.

No API keys are needed.

```sh
uv sync --locked

# One layer, one scenario, one repeat:
uv run python -m canitrace.measure --subject openai-python --layer L3 --scenario chat.basic --repeats 1

# Every layer and scenario of a subject, three repeats each:
uv run python -m canitrace.measure --subject openai-python
```

Each case is written to `measurements/<subject>/<layer>/<scenario>.v<N>/`: `result.json`,
`summary.json` and one directory per repeat with the raw evidence. The command prints a JSON
summary per case and exits 0 when every result was written, including results with flaky checks.
`--jobs N` measures up to four cases at once; `--all` measures the whole catalogue.

To see results as pages, build the site from the committed results (no Docker needed):

```sh
uv run python -m canitrace.site --results results --out site
```

Open `site/index.html`. To build it from your own measurements, add them to a copy of the results
tree first with `uv run python -m canitrace.results add <measurement-dir> --to <tree>`.

If a run is interrupted, `uv run python -m canitrace.runner cleanup` removes leftover containers
and networks.

## Add a subject

A subject is a directory `subjects/<id>/` with:

- `subject.toml`: id, package and version, runtime, scenarios, layers (what each adds, its
  configuration, how it starts and its lock file), and any `not_applicable` checks with a reason;
- a `Dockerfile` built from the pinned runtime image;
- a driver that runs one scenario the way an application would;
- per layer, its inputs and hashed lock (`requirements.in` and `requirements.txt`, `package.json`
  and `package-lock.json`, or a Gradle build with `gradle.lockfile` and
  `gradle/verification-metadata.xml`).

Code shared by several subjects of one language lives in [`subjects/_shared/`](subjects/_shared/).
Copy the closest existing subject and adapt it. The catalogue tests check the document against
its files and locks.

Before choosing layers, research what exists for the subject today: its own options, its vendor's
packages, the OpenTelemetry project's packages. Record the date and the sources in
`subject.toml`. Do not measure deprecated or frozen packages. A subject on a provider API that is
not mocked yet needs a new mock and an ADR. [CONTRIBUTING.md](CONTRIBUTING.md) has the details.

## How results are published

- **Results** (`result.json` plus each repeat's manifest and evidence index) are committed under
  [`results/`](results/), through a reviewed pull request. They are never edited by hand.
- **Evidence** (the raw files of each run) is packed into one deterministic bundle per run, named
  by its digest, and attached to a pre-release named `evidence-YYYY-MM-DD`. Anyone can fetch and
  verify a bundle and score it again:

  ```sh
  uv run python -m canitrace.evidence fetch <digest>   # needs the GitHub CLI
  ```

- **The site** is built by CI from `results/` alone. Besides a page per subject and layer, it
  writes a recipe per subject (`api/v1/`), `llms.txt`, and `instrument.md`, a procedure a coding
  agent can follow to instrument a repository with the measured set-ups.
- **The data** (the `api/v1/` documents) is attached to a release named `data-YYYY-MM-DD-<short
  sha>` on every push to `main`; see [Using the data from other tools](#using-the-data-from-other-tools).
- **CI** runs every subject end to end in the sandbox on each pull request, and on an unchanged
  main every Monday to catch rot. A weekly drift report lists subject packages with newer
  releases.

## Using the data from other tools

Every push to `main` publishes the machine-readable data as a release named
`data-YYYY-MM-DD-<short sha>`, so a tool can use it without the site. The newest `data-*` release
is the current data. Each holds two assets:

- `canitrace-api-v1.tar.gz`, the `api/v1/` documents: `api/v1/index.json` and one recipe per
  subject in `api/v1/subjects/*.json`, with their JSON Schemas;
- `canitrace-api-v1.tar.gz.sha256`, its digest in `sha256sum` format.

```sh
tag=$(gh release list --repo OWNER/NAME --json tagName --jq '[.[] | select(.tagName | startswith("data-"))][0].tagName')
gh release download "$tag" --repo OWNER/NAME --pattern 'canitrace-api-v1.tar.gz*'
sha256sum --check canitrace-api-v1.tar.gz.sha256    # shasum -a 256 -c on macOS
tar -xzf canitrace-api-v1.tar.gz
```

Every document carries its schema version in its `schema` field (for example
`canitrace.recipe/1`); read that before using a field. What `api/v1/` promises is in
[ADR-0034](docs/adr/0034-api-v1-contract.md). The archive is reproducible: the same documents
give the same bytes (`uv run python -m canitrace.site.publish --site site --out dist`).

## Design decisions

Every decision about how things are measured, scored or published is an ADR in
[`docs/adr/`](docs/adr/). Good starting points:
[measurement model](docs/adr/0009-measurement-model.md),
[rubric and scoring](docs/adr/0010-rubric-and-scoring.md),
[sandbox runner](docs/adr/0012-sandbox-runner.md),
[subjects and measuring](docs/adr/0013-subjects-and-measuring.md),
[rubric v2](docs/adr/0033-agent-scenarios.md).

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and the
[code of conduct](CODE_OF_CONDUCT.md).

## License

[Apache-2.0](LICENSE)
