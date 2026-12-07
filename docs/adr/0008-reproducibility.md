# ADR-0008: Reproducibility contract

- Status: accepted
- Date: 2026-12-07

## Context

The measured ecosystem changes weekly: new releases, renamed attributes, retired base images,
yanked packages. A harness that works once and fails on the next rerun is worthless for tracking
change over time.

## Decision

1. **Everything a result depends on is pinned and stamped into it:** subject and instrumentation
   package versions with their full lock file, container images by digest, the harness commit, the
   scenario, the rubric version and the semantic conventions version.
2. **Measuring and scoring are separate.** Containers produce evidence once. Scores are a pure
   function of evidence, rubric version and semantic conventions version, so a rule change is a
   reanalysis, not a rerun.
3. **One variable at a time.** A new release of a package is measured against the last reviewed
   lock with only that package changed.
4. **Determinism is measured, not assumed.** A result is published only if repeated runs agree;
   disagreements are recorded as flaky.
5. **Rerun all the time.** Scheduled runs on an unchanged tree detect rot within days.

## Consequences

The schemas for run manifests, evidence and results come first and are versioned. Built subject
images are kept by digest so that a yanked package does not make a result unreproducible.
