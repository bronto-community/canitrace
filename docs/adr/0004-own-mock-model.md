# ADR-0004: Own the mock model

- Status: accepted
- Date: 2026-12-07

## Context

Every score compares a subject's telemetry with what the mock model knows happened (calls, tokens,
tool calls, errors). The mock is therefore the ground truth: a bug in it becomes a wrong score for
every subject. The prototype used a third-party mock, pinned to a version.

## Decision

canitrace owns its mock model. It is built one provider protocol at a time, each with:

- tests for every response shape the scenarios use, streaming included;
- a fidelity test that compares its responses with recorded responses from the real API;
- a journal of what it was asked and what it answered, which is the ground truth for scoring.

## Consequences

More work before the first measurement, and each new provider protocol (for example a cloud
provider's own API) is a deliberate piece of work. In return, ground truth is under our control,
tested, and changes only through reviewed commits.
