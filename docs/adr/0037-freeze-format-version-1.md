# ADR-0037: Format version 1 is frozen

- Status: accepted
- Date: 2026-12-22
- Amends: ADR-0009 (versioning: when a schema is frozen), ADR-0027 (section 4), ADR-0034 (the
  open item "freeze v1 now, or wait for rubric v2")

## Context

ADR-0009 kept every schema a draft until a result written with it was published, and ADR-0027 and
ADR-0033 moved that point to the first public publication. ADR-0034 then said what `api/v1/`
promises, and left open whether to freeze now or wait for rubric v2 (milestone #50). Rubric v2
arrives as data and a new `rubric` value, not as a new schema version (ADR-0033), so waiting
gains nothing.

## Decision

**Format version 1 is frozen as of 2026-12-22**: the document schemas (`result`, `run-manifest`,
`evidence-index`, `rubric`, `scenario`, `subject`, `eval`, `recipe`, `recipe-index`) and the
documents under `api/v1/`, scored with rubric v2 as it is. Every `*.v1.json` file is listed with
its digest in `src/canitrace/schemas/FROZEN`, and `test_frozen_schemas_are_unchanged` fails if
one changes. The text "draft until the first publication" is gone from the schemas, the README,
`llms.txt` and the ADRs it was in.

**What may still change in a version 1 file** is exactly what ADR-0034 allows: optional fields,
and new values in its open lists. Such a change edits the schema and its line in `FROZEN` in the
same pull request, and its description names ADR-0034. Anything else is a new schema version in a
new file (and, for `api/v1/`, `api/v2/`). Internal fields (ADR-0034) stay outside the promise.

## Decided with it: the eval's guard on README.md

The prompt eval (ADR-0030) keeps forbidding agents from editing `README.md`: guard
`diff_in_bounds` allows only the files `eval.toml` lists, the bootstrap file, the entry file's
import lines and a few named edits, and a README is none of them. A recipe is applied to a
repository, not documented in it. No code changes.

## Consequences

- Readers can build on the public fields of `api/v1/` before the repository is public.
- A change to a frozen schema needs a reason in an ADR, which is deliberate.
- Going public (`docs/go-public.md`) no longer includes a freeze step.
