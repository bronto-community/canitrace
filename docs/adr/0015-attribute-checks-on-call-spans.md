# ADR-0015: Attribute checks on call spans

- Status: accepted
- Date: 2026-12-08
- Amends: ADR-0010 (How a check is scored)

## Context

ADR-0010 scores capability "on any span" and conformance "on a span carrying
`gen_ai.operation.name`", while the `span.*` checks use only the call span. With frameworks
measured (ADR-0013), a trace holds more than the model call: Pydantic AI emits an
`invoke_agent` span around the `chat` span, LangChain emits chain spans. A framework that put a
call attribute such as `gen_ai.request.model` only on such a wrapper span would pass a check the
site describes as "on the call span", while a reader filtering on model-call spans would not find
it there.

## Decision

- Attribute checks (`call.*`, `usage.*`, `error.type`) read only the call spans, as defined in
  ADR-0010, on both axes.
- An attribute found only on a span that is not a call span is `fail` on both axes, with the note
  "present only on non-call span <name>", not `missing`: the subject emits it, in the wrong place.
- This stays rubric version 1. No check is added or removed, and rescoring the committed evidence
  of all 27 results gave byte-identical results, so no published outcome changes.

## Consequences

- Scores match what the site says each check means.
- A framework that reports call data only on its own spans is shown as failing, with the span named,
  rather than passing or missing.
- Results measured before this change stay valid; a later rubric version need not revisit this.
