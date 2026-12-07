# ADR-0010: Rubric, scenarios and scoring

- Status: accepted
- Date: 2026-12-07

## Context

ADR-0009 fixed the documents and outcomes but not how a check reaches an outcome. That needs a
curated list of checks (the rubric), the true values each scenario produces, and a scorer that
turns raw OTLP into a result without judgement calls hidden in code.

The GenAI semantic conventions moved out of the main semantic-conventions repository after
release 1.41.0 into their own repository, whose first release (0.1.0) renames some attributes and
metrics (for example `gen_ai.usage.cache_creation.input_tokens` became
`gen_ai.usage.cache_write.input_tokens`, and the inference metrics got new names). Instrumentations
in use today implement the 1.3x–1.41 names.

## Decision

### Scenarios carry the truth

Each scenario is a document (`canitrace.scenario/1`) shipped in the package: id, version, the
provider API it speaks, and its true values (number of model calls, operation, provider, request
and response model, response id, finish reasons, token counts, whether the call fails). The mock
model (F3) serves exactly these values, so a check compares against what really happened.

Rubric version 1 uses three scenarios: `chat.basic`, `chat.cached` (input tokens include the
cached tokens, as the provider reports them) and `chat.error` (HTTP 429, no retries).

### The rubric

The rubric is a curated TOML document (`canitrace.rubric/1`), validated like every other document,
naming the semantic conventions version it targets. Rubric version 1 targets semconv **1.41.0**;
the names of the new GenAI repository become a later rubric version. Each check states:

- an id, a title and its spec backing;
- the scenarios it applies to (a check is left out of a result for other scenarios; that is not
  `not_applicable`);
- a probe: what to look at and what to expect. Probes are a span attribute, the call span's kind,
  name or status, the number of call spans, or a metric.

Span attribute and metric probes name the semantic-convention name and type plus **aliases**:
other names for the same information, each with its source (an older semconv version,
OpenInference, OpenLLMetry). Only names known to mean the same thing are listed.

### How a check is scored

- **Capability** looks under the canonical name and every alias, on any span, and compares
  leniently: `"23"`, `23.0` and `23` are the same count, `"stop"` is the same as `["stop"]`. If any
  value matches the truth it passes; if values exist but none match it fails; otherwise missing.
- **Conformance** looks only under the canonical name and compares strictly: the exact type, on a
  span carrying `gen_ai.operation.name`. Aliases never count for conformance.
- **Present but wrong is `fail`, not `missing`.** An input token count that leaves out cached
  tokens, or a response model copied from the request, fails both axes.
- **The call span** is a span carrying one of the rubric's model markers whose operation, if
  stated, matches the scenario. Kind, name and status checks look at call spans; they have no
  aliases, so both axes agree. `span.single` counts call spans per model call and catches double
  instrumentation; it has no spec backing.
- **Metrics** are read per stream: the latest point of a cumulative stream, the total of a delta
  stream. Conformance also checks the instrument, the unit and the required attributes.
- **Unreadable evidence is `error`, not `missing`**: a malformed or uncaptured export says nothing
  about the subject.
- **`not_applicable`** is passed in from the subject's catalogue entry and must name a check of
  the scenario; it is never inferred.
- **Repeats** are scored one by one; if they disagree the outcome is `flaky` with the per-repeat
  outcomes, otherwise the common outcome (and its note, when every repeat gave the same note).

### Purity

`score` takes the repeats (manifest, evidence index, parsed telemetry), the rubric and the scorer
identity, and nothing else: no clock, no environment, no network. It refuses repeats that do not
belong together (index naming another manifest, repeats out of order, manifests that differ
beyond the run id, time and repeat). Golden results are committed for every rule above, and a test
scores each case twice and compares bytes.

## Consequences

- Adding or reinterpreting a check is a rubric change with a new rubric version, reviewed as data,
  and old evidence can be rescored with it.
- Aliases make capability fair to instrumentations that predate or ignore the conventions, while
  conformance stays strict.
- Lenient capability comparison is a judgement encoded in one place; widening it is a scorer
  change covered by the golden tests.
- Moving to the new GenAI conventions repository is a new rubric version, and the `semconv` input
  will then need to name that repository's release.
