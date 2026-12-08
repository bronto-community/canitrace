# ADR-0020: A verdict per subject

- Status: accepted
- Date: 2026-12-08
- Amends: ADR-0014 (the subject and index pages)

## Context

A subject page shows every layer's matrix, but the reader of view 2 ("I've chosen my SDK") mostly
asks one question first: which layer should I use to get the best telemetry? Answering it by eye
means adding counts across layers and scenarios, and two readers can weigh ties differently. The
answer must be computed, not judged, so that it follows the results when they are re-measured,
and must be honest about what it does not cover.

## Decision

Each subject page opens with a **verdict**: the layer that gives the best telemetry, computed in
`canitrace.site.verdict` from the subject's committed results only, when the page is built.

### The rule

1. **Only layers measured on every scenario of the subject are compared.** A scenario is its id
   and version; the subject's scenarios are those any of its layers has a result for. A layer
   measured on fewer scenarios would otherwise win or lose by having fewer checks scored, so it
   is left out and listed as "not compared". Comparing each pair of layers over the scenarios
   they share was rejected: it can rank A over B, B over C and C over A, and the counts shown
   would no longer be over the same scenarios.
2. **Most capability passes wins**, summed over those scenarios. Only `pass` counts; `fail`,
   `missing`, `flaky`, `error` and `not_applicable` do not. Capability first because it answers
   "is the information there and correct", which is what a reader can use.
3. **A tie goes to more conformance passes.**
4. **A tie on both goes to the layer preference**, one constant (`LAYER_PREFERENCE`): native
   first (L0, then L1), then the vendor's own instrumentation (L2), then OpenTelemetry
   instrumentation (L3), then later layers. A new layer id is placed in that constant when it is
   added: the zero-code ("auto") variant of L3 right after L3, OBI (eBPF instrumentation outside
   the process) after that. An id not listed ranks after every listed one, by id, and a test
   keeps every committed layer listed. Native first because it adds nothing to install or keep
   up to date.

There is no verdict when no layer is measured on every scenario or when no compared layer passes
a single capability check; the page says so.

### What the page shows

- The winning layer with the title and packages the page already shows for it (for a native
  layer, the subject package it is built into), its capability and conformance counts (passes
  out of scored checks, summed), the runner-up's counts, which step decided, the scenarios it is
  summed over and any layer not compared.
- A **pre-release** flag when a package the winner adds (for a native layer, the subject package)
  has a pre-release version: a PEP 440 `a`, `b`, `rc` or `dev` release (`1.3b0`, `2.0rc1`,
  `1.0.dev3`) or a SemVer pre-release (`1.0.0-beta.1`). The versions come from the run manifests
  the results already carry; nothing new is recorded.
- The caveat that the verdict covers telemetry only, not overhead, maintenance or layers used
  together, and a link to a "How the verdict is chosen" section stating the rule above.
- On the index page, one line per subject with the verdict, its counts and the pre-release flag,
  linking to the subject's verdict.

Everything is escaped and built in a fixed order like the rest of the site (ADR-0014).

## Consequences

- The verdict changes with the results and is reviewed with them in the golden pages.
- Today: openai-python, langchain-python and anthropic-python get L3 (36/36 capability, 33/33
  conformance), all flagged pre-release (`opentelemetry-distro` 0.67b1 and the GenAI
  instrumentations at 1.3b0); pydantic-ai-python gets L1, tied with L2 at 32/36 and 29/33 and
  decided by preference.
- Summing counts weighs scenarios by how many checks they score; a scenario with more checks
  counts more. A weighting would be a judgement this rule avoids.
- Adding a layer needs a place in `LAYER_PREFERENCE`; a layer measured on only some scenarios
  stays out of the verdict until it is measured on all of them.
- Overhead, maintenance and combinations of layers are not measured; a verdict on them needs
  measurements first.
