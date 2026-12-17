# ADR-0031: Duplicate telemetry

- Status: accepted
- Date: 2026-12-11
- Amends: ADR-0010 (rubric version 2: duplicate checks), ADR-0029 (combinations declared next
  to layers), ADR-0020 (combinations are not compared), ADR-0027 (the recipe's `avoid` list and
  `instrument.md`), ADR-0013 (the mock journal)

## Context

Users rarely run one instrumentation. They end up with two by following two pieces of
documentation, by installing a zero-code bundle that finds everything, or by adding a sidecar to
an application that already traces. Then the same thing is reported twice:

- an SDK's own tracing next to an OpenTelemetry instrumentation of the same SDK (the Anthropic
  Python instrumentation's README says so and asks to turn the SDK's tracing off; ADR-0013);
- a framework's instrumentation next to the instrumentation of the provider SDK it calls;
- OBI next to tracing in the process (anthropic-python and anthropic-node: two call spans on a
  success; ADR-0021, ADR-0026);
- on a JVM, the Java agent's module next to a library's own Micrometer-based spans (no JVM
  runtime yet);
- two HTTP client spans for one request, from two HTTP instrumentations or an SDK span and a
  transport span both of kind CLIENT;
- two `traceparent` headers on one request (anthropic-node's L3-auto: the SDK's propagation and
  the undici instrumentation; ADR-0026);
- metrics recorded twice for one call, so a backend that sums them counts double;
- spans exported twice because a second exporter was added to a provider that already had one.

Today only `span.single` ("exactly one span per model call", ADR-0010) catches part of this, and
only within one layer. The double `traceparent` could not be shown in evidence: the mock journals
header names as a set. A recipe carries a caveat `duplicate-spans` when the recommended layer
fails `span.single`, but it cannot say "don't also install X", because no combination was
measured. Issue #29 lists "exactly one GenAI call span per call when layers combine" as a rubric
v2 candidate.

## Decision

### What counts as a duplicate

Each count is compared with a truth the scenario or the mock already knows: the number of model
calls (scenario) and the number of HTTP requests (mock journal). Rubric version 2 gets these
checks; none has semantic-convention backing except where noted.

| Check | Counts | Expect |
| --- | --- | --- |
| `dup.call_span` | spans with a model marker and the scenario's operation, from any scope, in or out of the process | one per model call (replaces `span.single`) |
| `dup.http_span` | HTTP CLIENT spans whose server is the mock | at most one per request |
| `dup.propagation` | `traceparent` headers per request, from the journal | at most one (W3C Trace Context defines one header; the wording is cited in the rubric) |
| `dup.metric` | data points of each GenAI client metric over all streams | the scenario's count per call, not a multiple of it |
| `dup.export` | spans with the same trace id and span id | each exported once |

`dup.http_span` and `dup.propagation` count "at most one", because no HTTP span and no header is
not a duplicate (other checks or none cover that). `dup.export` is what a second exporter on the
same provider leaves; two SDK pipelines with separate providers show up in the other counts.

The mock journals, next to the header names, the number of times each propagation header
(`traceparent`, `tracestate`, `baggage`) occurs in a request. Counts only, never values.

These checks apply to every layer, not only to combinations. A layer that duplicates on its own,
as L3-auto's `traceparent` does or OBI with an SDK whose tracing is on by default, gives a user of
that layer the duplicates, so they belong in its score. Rubric version 2 re-scores all evidence;
evidence without the journal's header counts is `error` for `dup.propagation`, so every subject is
measured again with the new mock, together with the other v2 changes.

### Combinations are declared like layers

A combination is a setup made of two layers at once. It is declared in `subject.toml` in its own
table, next to `layers`, with the fields a layer has (ADR-0029) and one more:

```toml
# subjects/langchain-python/subject.toml
[combinations.l3-with-openai-l3]
combines = ["L3", "openai-python:L3"]
lock = "combinations/l3-with-openai-l3/requirements.txt"
start = "opentelemetry-instrument python {entrypoint}"

[combinations.l3-with-obi]
combines = ["L3", "OBI"]
start = "opentelemetry-instrument python {entrypoint}"
```

- The id is a lower-case slug; results go under `<subject>/combinations/<id>/`. Layer ids stay
  the fixed list of the subject schema, so nothing that reads layers sees a combination by
  accident.
- `combines` names two layers: of this subject, or of another subject of the same runtime whose
  package is in this subject's lock (a framework and the provider SDK it calls).
- The catalogue derives packages and configuration as the union of the two and refuses a
  conflict: the same package at different versions, or the same variable with different values.
  A combination that needs a value of its own (to turn the SDK's tracing back on, for example)
  states it in `config`, and the recipe shows it.
- A combination has its own lock, resolved from the union, and its own `start` and `bootstrap`,
  checked by ADR-0029's rules. The bootstrap is what a user who followed both documents would
  have: both set-ups in one file, on one SDK pipeline. A combination with OBI has no lock or
  bootstrap of its own: it runs the sidecar next to the other layer's image, as OBI runs next to
  L0's today.
- The driver checks that both parts took effect, as it does for single layers.

Combinations are measured and scored like layers, with the same scenarios and repeats. They are
not in `LAYER_PREFERENCE` and **not compared for the verdict** (ADR-0020): the verdict answers
which one setup to use; a combination answers what happens if you also have something else.

### Which combinations

Not all pairs: most pairs nobody runs, and many cannot share a lock. A combination is declared
when dated public evidence (ADR-0013's rule) shows users end up with it:

1. **Documentation leads there**: a package's documentation tells users to also install or keep
   another (a framework's guide that adds the provider instrumentation; an SDK whose tracing is
   on by default under an instrumentation that does not turn it off).
2. **A bundle leads there**: a zero-code bundle installs both by default. L3-auto already is
   such a combination and is measured.
3. **Dependency data shows it**: public dependency files list both packages together often
   enough to matter. The source and the query are recorded with the date.
4. **The eval shows it** (ADR-0030): an agent following `instrument.md` produced it in an
   attempt.

Each subject gets at most three, with the recommended setup always one of the two parts. The
first candidates, each to be confirmed by research before it is declared: the in-process winner
plus OBI for every subject; anthropic-python's L3 without `ANTHROPIC_OPEN_TELEMETRY=false`;
langchain-python's L3 plus openai-python's L3; vercel-ai-node's L2 plus openai-node's L3;
pydantic-ai-python's L1 plus its L2. A JVM runtime, when added, brings the Java agent plus a
library's own Micrometer observations.

### How it shows

The ring and the verdict use rubric v2, so a recommended setup that duplicates on its own loses
the points it should. Combinations never enter the ring.

**Recipe** (`canitrace.recipe/1`, an added optional field, no new version): `avoid`, one entry per
measured combination that fails a `dup.*` check the recommended layer passes alone. Each entry
names what the other part adds (packages, configuration, the sidecar), the checks that failed with
the observed counts ("2 call spans per model call"), and, when one was measured, the setting that
removes the duplicate with its evidence. Only measured combinations produce entries, from fixed
templates per check, nothing written by hand. A recommended layer that fails a `dup.*` check
itself keeps a caveat: `duplicate-spans` for the span checks, and two new kinds,
`duplicate-headers` and `duplicate-metrics`, added to the draft schema's enum.

**Subject page**: each `avoid` entry appears in the step it concerns as "Don't also ..."
("Don't also install `@opentelemetry/instrumentation-undici` with the SDK's propagation on: each
request carries two `traceparent` headers"), with the remedy when one was measured. The layers
page (level 3) shows combinations as extra columns after the single layers, under "Combined
with", including the `dup.*` rows.

**`instrument.md`**: before installing, look for each `avoid` entry's packages, start command
and settings in the repository, and remove them, apply the remedy, or ask. When two lookups both
return a recipe and one subject's package is the other's `app` package (a framework over its
provider SDK), apply the framework's recipe only. Never add a second instrumentation for a call
the recipe already covers, and never add a second exporter to a pipeline the repository already
has. ADR-0030's guard 7 checks this with the `dup.*` checks.

### Issue #29

This ADR takes #29's third candidate, one GenAI call span per call when layers combine, and widens
it to HTTP spans, propagation headers, metrics and exports. Service identity and scope placement
stay in #29 for rubric v2, unchanged. `span.single` goes in rubric v2; `dup.call_span` counts the
same spans and also those without an instrumentation scope, as OBI leaves them.

## Alternatives not taken

- **Measuring all pairs of layers.** Combinatorial, mostly setups nobody has, and many pairs
  cannot share one lock.
- **Keeping `span.single` only.** It misses headers, HTTP spans, metrics and double export, which
  users hit as often.
- **Counting duplicates once in the scorer.** It would hide what a user's backend receives.
- **A separate finding outside the rubric.** A layer that duplicates by itself would keep a full
  ring while its users get two spans per call. Combinations stay out of the ring through the
  verdict rule instead.
- **Detecting duplicates from trace shape** (a child span with the parent's name). Fragile across
  instrumentations; counts against the scenario's and the journal's truths are not.
- **A hand-written "don't combine" list.** It would drift from what was measured.

## Consequences

- Rubric v2 re-scores everything and needs one new measurement of every subject for the journal's
  header counts. Some rings go down where a layer duplicates on its own (L3-auto of
  anthropic-node, OBI where the SDK traces itself); that is the point.
- Combinations cost measurement time per subject; the limit of three per subject and the evidence
  rule keep that bounded.
- `subject.toml` gains a `combinations` table, and the catalogue a cross-subject reference,
  checked like the shared bootstraps. The run manifest records the combination's id and its two
  parts.
- The recipe can finally say "don't also install X", with evidence.
- Which combinations are measured is a judgement, recorded with dated sources; the eval
  (ADR-0030) is the check that the list misses nothing agents commonly produce.

## Decided on acceptance

1. An SDK's GenAI CLIENT span over a transport's HTTP CLIENT span is not a duplicate: they are
   two layers of one call, which the conventions allow. `dup.http_span` counts only spans with
   HTTP attributes.
2. At most three combinations per subject. The in-process winner plus OBI is measured only
   where OBI is the verdict.
3. The source and threshold for dependency data (rule 3) are decided with the first
   combination chosen by that rule; until then rules 1, 2 and 4 select combinations.
4. The `dup.*` checks go into rubric v2 together with #29's other items, so all evidence is
   re-scored once.

## Amendment, 2026-12-17: nothing to duplicate

Measured under rubric 2, a setup that records nothing passed `dup.http_span` and
`dup.propagation`: no HTTP span and no `traceparent` header means no duplicate. Every
uninstrumented L0 then scored two passes per scenario, and its subject page read "Out of the box
you get 11" for a setup that sends no telemetry.

When a run recorded no span at all, both checks are `not_applicable` for that run, with the
note "nothing to inspect": a setup that records nothing has nothing to duplicate, so the check
neither passes nor fails and is not scored. A run with spans is scored as before, whether or not
it has HTTP spans or `traceparent` headers of its own. Narrower rules (not applicable without an
HTTP span, or without a header) were tried on the measured evidence and rejected: they gave
layers that record no HTTP spans fewer scored checks, and the verdict, which compares counts of
passes, then preferred the layers that do (bedrock-node's L3-auto over its L3, at 85% against
90%). This amends ADR-0009's rule that `not_applicable` is only declared: it is inferred here,
and only for these two checks. The other duplicate checks (`dup.call_span`, `dup.export`,
`dup.metric`) already report `missing` without spans or metrics of their own, as every other
check does. A setup whose repeats disagree on whether it records anything at all is `flaky`.
