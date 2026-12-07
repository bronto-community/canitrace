# ADR-0007: Vendor neutrality and no third-party company details

- Status: accepted
- Date: 2026-12-07

## Context

canitrace is maintained by people who work for an observability vendor and who talk to companies
that use the measured subjects. Its credibility depends on being neutral, and those companies'
details are not ours to publish.

## Decision

- Configuration uses standard OpenTelemetry variables. No observability backend is favoured; a
  backend may appear only as one example among others.
- No company or customer details appear anywhere in the repository, issues or published pages.
  Reasons to add or change a subject are stated in public terms (for example adoption).
- A denylist check enforces this in pre-commit on maintainers' machines. The list exists only
  there: not in the repository, not as a CI secret, because a list of the companies we talk to
  is itself the information we must not publish. Hits are reported by file and line, never by
  term.

## Consequences

Some context for decisions cannot be written down here and has to be restated in public terms.
The denylist must be maintained by each maintainer locally, and contributions from people without
one are checked in review.
