# ADR-0034: What api/v1 promises: public and internal fields

- Status: proposed
- Date: 2026-12-21
- Amends: ADR-0027 (section 4, versioning of `api/v1/`)

## Context

`api/v1/` (ADR-0027) publishes two documents for tools and coding agents: the recipe index
(`canitrace.recipe-index/1`) and one recipe per subject (`canitrace.recipe/1`), with their JSON
Schemas next to them. ADR-0027 says only that adding an optional field is not a new version and
that anything else is `api/v2/`. Read strictly, that freezes every field, including some that
exist for this repository rather than for readers:

- repository paths and digests that tie a recipe to the committed locks and set-up files
  (`install.lock`, `bootstrap.source`): they follow the repository's layout;
- how the verdict was reached (`verdict.decided_by`, `runner_up`, `not_compared`, and per layer
  `lost_on` and `lacks`): rubric v2 work on combinations (ADR-0031) is likely to change the rule;
- what the prompt eval reads (`expect.content.off_loses`, ADR-0030).

Before the URL is public (milestone #50), a reader needs to know which fields they can build on.
The answer has to live in the schema, where tools read it, and a test has to keep it complete.

## Decision

**Every property is classified in its schema.** Each property declaration in
`recipe.v1.json` and `recipe-index.v1.json` carries the annotation `"x-contract"` with the value
`"public"` or `"internal"`. JSON Schema 2020-12 treats unknown keywords as annotations, so
validation is unchanged; the `x-` prefix is the common convention for such extensions. Property
declarations inside `if`, `then`, `else` and `not` only constrain properties declared elsewhere
and are not classified. A property under an internal one is internal; none is marked public.

**Internal fields** are exactly these:

| Field | Why internal |
| --- | --- |
| `verdict.decided_by`, `verdict.runner_up`, `verdict.not_compared` | how the verdict was reached; the outcome, `verdict.layer`, is public |
| `layers[].lost_on`, `layers[].lacks` | the same, per layer |
| `recipes[].install.lock` (`format`, `path`, `sha256`) | a path and digest in this repository |
| `recipes[].bootstrap.source` (`path`, `sha256`) | the same, for the set-up file |
| `recipes[].expect.content.off_loses` | read by the prompt eval (ADR-0030) |

Everything else, the whole index included, is public. A test lists the internal fields, so
changing the list changes this ADR.

**The promise for public fields** within version 1 (path `api/v1/`, `schema` tags ending in `/1`):

- A public field keeps its name, its place, its type and its meaning. It is not removed, not
  renamed, not made optional or nullable, and none of its values changes meaning.
- Without a new version we may add optional fields (public or internal), and add values to these
  open lists: layer ids, check areas, caveat kinds, gap outcomes and ecosystems (index keys and
  `package.ecosystem`). A reader ignores fields it does not know and treats an unknown value in
  those lists as something it cannot act on.
- Free text (titles, `summary`, caveat `text`, notes, reasons, hints, `observed`,
  `install.command`) is public as a field; its wording may change at any time. Read the
  structured fields instead of parsing it.
- The data changes with every measurement: versions, scores, dates and digests are values, not
  format.
- Anything else, such as removing a public field or changing its type, is a new version under
  `api/v2/`, and `api/v1/` keeps being published for at least one rubric version after
  (ADR-0027, unchanged).

**Internal fields** may change shape or meaning, or go away, within version 1 without notice.
They stay in the documents because the site and the eval use them and because they are honest
provenance; readers must not depend on them.

**Validating.** The schemas are strict (`additionalProperties: false`, ADR-0009), so a copy of a
schema taken earlier can reject a later document that only added an optional field. A reader
that validates uses the schema published next to the data, or checks public fields only.

**Where it is said.** The schemas' descriptions point here; `llms.txt` states the promise in
short; `instrument.md` names only public fields, and a test holds both text files to that. The
design mock-up's schema copies are kept equal to the packaged ones by a test.

## Consequences

- A tool or agent can tell from the schema alone what it may rely on, and a test fails when a new
  property is added without a classification.
- The verdict rule and the repository's layout can change before and after the freeze without a
  new format version.
- ADR-0009 still says that a frozen schema file never changes. Whether the optional additions
  above go into a new schema file or are allowed under version 1 after the freeze is decided
  with the open item "freeze v1 now, or wait for rubric v2" (#50); this ADR only says which
  changes are compatible.
