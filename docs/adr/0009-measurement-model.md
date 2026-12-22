# ADR-0009: Measurement model and document schemas

- Status: accepted
- Date: 2026-12-07

## Context

ADR-0008 separates measuring from scoring and requires every result to name exactly what it was
computed from. That needs a fixed vocabulary and versioned documents before any runner, mock or
scorer exists, so that later stages cannot quietly invent their own shapes.

## Decision

### Vocabulary

- **Subject**: one SDK or framework in one language, identified by a slug and a package in its
  ecosystem (for example a PyPI or npm package).
- **Layer**: how telemetry is obtained for a subject.
  - `L0`: native, default settings.
  - `L1`: native, all telemetry options turned on.
  - `L2`: an instrumentation package from the subject's own vendor.
  - `L3`: an OpenTelemetry project instrumentation package.
  - `L3-auto`: the OpenTelemetry project's zero-code bundle as shipped (added by ADR-0019).
  - `OBI`: L0 with OpenTelemetry eBPF Instrumentation next to the process (added by ADR-0021).
  - `L4`: third-party instrumentation. Listed in the catalogue, never run, so never in a document.
- **Scenario**: a scripted interaction (for example a plain chat call, a streamed call, a tool
  call, a cached call, a rate-limit error), identified by a slug and an integer version. The mock
  model knows the true values for every scenario (token counts, model name, finish reason, error),
  so checks verify values, not only presence.
- **Check**: one question asked of the telemetry, identified by a slug, defined in the rubric.
- **Run**: one execution of one subject, layer and scenario in the sandbox.

### Three documents

1. **Run manifest** (`canitrace.run-manifest/1`): the inputs of a run, written before it starts.
   Harness commit, subject package and version, layer packages and configuration, scenario,
   mock version and script digest, image digest, runtime, lock file digest, and which repeat this
   is.
2. **Evidence index** (`canitrace.evidence-index/1`): what a run produced. The manifest digest, the
   exit status, and every captured file (OTLP traces, metrics and logs, the mock journal, egress and
   DNS logs, console output, file system changes, the lock file) with its kind, media type, size and
   SHA-256. Raw OTLP is the evidence; any normalised view is derived from it. The digest of the
   evidence index is the digest of the evidence bundle.
3. **Result** (`canitrace.result/1`): what the scorer concluded. It names its inputs (one evidence
   digest per repeat, rubric version, semantic conventions version, scorer version and commit) and
   one entry per check.

### Two axes per check

Every check has a **capability** outcome: does the telemetry carry this information, correctly,
under any name (known aliases count). Checks backed by the semantic conventions also have a
**conformance** outcome: is it carried under the semantic-convention name and type of the targeted
semantic conventions version. Each check states its **spec backing**: `stable`, `development`,
`proposed` or `none`. A check with backing `none` has no conformance outcome.

### Outcomes

- `pass`: present and correct.
- `fail`: present but wrong (wrong value, type or placement).
- `missing`: expected and not emitted.
- `not_applicable`: the subject cannot do what the scenario asks. This is declared in the subject's
  catalogue entry and reviewed, never inferred from missing telemetry. One exception, ADR-0031's
  amendment of 2026-12-17: a duplicate check on a run with nothing it could count.
- `error`: the scorer could not evaluate the check.
- `flaky`: repeats disagree. The per-repeat outcomes are then recorded with it.

### Identity and hashing

Documents are hashed in a canonical JSON form: keys sorted, no insignificant whitespace, UTF-8,
one trailing newline. Documents contain no floating-point numbers, so the canonical form needs no
number formatting rules; durations and sizes are integers. Timestamps are UTC, to the second, in
the form `2026-12-07T09:00:00Z`.

Results contain no wall-clock time, so scoring the same inputs twice gives byte-identical output.

### Versioning

Each document carries its kind and integer major version in `schema`. Schemas are strict: unknown
fields are rejected. Any change to a schema is a new version in a new file; older versions stay in
the repository so older documents stay valid against the schema they were written for. A schema
version is frozen once it is listed with its digest in `src/canitrace/schemas/FROZEN`; a test
fails if a listed file changes. Version 1 of every schema was frozen on 2026-12-22 (ADR-0037); a
compatible addition (ADR-0034) changes the file and its digest in one reviewed change.

Rules that JSON Schema cannot express (unique and sorted artifact paths, a repeat index below the
repeat count) are checked in code next to the schema validation, and both run on every document
the harness reads or writes.

## Consequences

- Runner, mock and scorer have fixed contracts to build against, and each can be tested alone.
- A changed rubric or semantic conventions version produces new results from old evidence without
  rerunning anything.
- Because `not_applicable` is declared and not inferred, an SDK cannot score well by emitting
  nothing.
- Integer-only documents rule out fractional values; anything fractional (rates, scores) is
  computed when a page is built, not stored.
- Every schema change costs a version bump once frozen, which is deliberate.
