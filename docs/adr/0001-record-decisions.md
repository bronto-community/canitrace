# ADR-0001: Record decisions as ADRs

- Status: accepted
- Date: 2026-12-07

## Context

canitrace publishes measurements about other people's projects and has to stay credible for
years. Its rules (what is measured, how it is scored) will change. In the prototype, such changes
were made several times within days, and the reasons were scattered across notes and chats.

## Decision

Every decision about what is measured, how it is scored, how it is published, or how the project
is built and secured is recorded as an ADR in `docs/adr/`, numbered, never edited after
acceptance, and superseded by a later ADR when it changes.

## Consequences

A published score can always be traced to the rules that produced it. Changing a rule costs a
short document.
