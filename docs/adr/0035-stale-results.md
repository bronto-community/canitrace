# ADR-0035: When a result counts as stale

- Status: accepted
- Date: 2026-12-21
- Amends: ADR-0014 (what a subject page shows), ADR-0027 (the recipe and the index)

## Context

A subject's results are measured once and then shown until someone measures again. The SDKs we
measure release often, and so do the instrumentations and the GenAI semantic conventions, so a
result can describe a world that has moved on. Milestone #50 asks when a result counts as stale
and how the site shows it.

What the repository knows when the site is built:

- each run's date (`created_at` in the run manifests), so per subject `measured.from` (its
  oldest run) and `measured.to`;
- the pinned versions, which must match the catalogue, or the build refuses the subject
  (ADR-0027). Moving a pin with `python -m canitrace.refresh` therefore always comes with a
  re-measure in the same change (ADR-0017, amendment of 2026-12-16).

What it does not know is whether a registry has a newer release. Only the weekly drift report
asks the registries (ADR-0017), and it writes an issue, not a file. The site build reads no clock
and no network, and the same results give byte-identical files (ADR-0014). A rule that needs
registry data or today's date at build time would break that, or need a new committed input.

Being behind upstream is also already handled where it matters to a reader: a project on a newer
release than the one measured gets `fit: assumed` (ADR-0027), and the drift report tells the
maintainers within a week.

## Decision

**The rule.** A subject's measurement is current up to and including `stale_after`, the date of
its oldest run (`measured.from`) plus **90 days**, and stale after it. The oldest run counts, so
a subject is only as fresh as the oldest result on its page. Age is the only cause: the build
has nothing else to go on, and staying within 90 days is the job of the drift report and
re-measuring.

**In the data.** Each `canitrace.recipe/1` document carries `stale_after` (public, ADR-0034),
and so does each entry of the index. The documents carry no build time or verdict on
staleness: they stay byte-identical for the same results, so a pinned snapshot keeps its
digests, and a reader with a clock compares `stale_after` with its own date.

**On the pages.** The page is marked against an **as-of date** given to the build:
`python -m canitrace.site --as-of YYYY-MM-DD`. CI passes the date of the commit it builds, so
the same commit always gives the same pages; without `--as-of`, the build takes the newest run's
date in the results tree, which keeps tests and local builds deterministic. A subject page shows
under the package, always: "Measured `<dates>` · current until `<stale_after>`". When the as-of
date is past `stale_after`, a note at the top of "How to get there" says **Stale.**, when it
was measured, until when it counted as current, and that the SDK and its instrumentation may
have changed since. The score and recipe stay: an old measurement is still the best we have.
Only subject pages depend on the as-of date.

**For agents.** `llms.txt` lists `stale after <date>` per subject and explains the rule.
`instrument.md` asks the agent to tell the user when today is after the subject's
`stale_after`; it still applies the recipe.

## Consequences

- A reader of any copy of the site or the JSON can tell whether it is stale, even from a
  snapshot that was never rebuilt; the page's own "current until" says so too.
- The stale note on a page appears only with a build after `stale_after`. The site is deployed
  on every push to main (ADR-0016); while nothing is pushed, the pages keep showing no note, but
  the "current until" date next to the package still tells the reader.
- Results in this tree come from re-measuring all subjects together, so today they all go stale
  together, 90 days after the run. Re-measuring on a schedule and on new releases (#50,
  "Freshness") is what keeps them current; this ADR only makes the age visible.
- If the drift data is ever committed (for example a weekly file written by CI), "a newer
  release past the seven-day cool-down" can become a second cause, published as an optional
  field without a new format version.
