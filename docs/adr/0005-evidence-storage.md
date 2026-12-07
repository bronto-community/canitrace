# ADR-0005: Store run evidence as GitHub release assets

- Status: accepted
- Date: 2026-12-07

## Context

Scores are computed from raw evidence (OTLP payloads, the mock journal, egress and DNS logs,
console output, files left behind). Evidence is too large for git, must stay available for as long
as its scores are published, and must be addressed by content so a result cannot silently point to
different evidence.

## Decision

Evidence is packed per run, addressed by its SHA-256, and stored as GitHub release assets in this
repository. Result files in git reference evidence by hash. This is the starting point; object
storage can replace it later through a new ADR without changing the hash-based references.

## Consequences

No extra infrastructure, budget or owner for now. GitHub's limits on asset size and count apply
and must be watched. Moving storage later means copying assets, not rewriting results.
