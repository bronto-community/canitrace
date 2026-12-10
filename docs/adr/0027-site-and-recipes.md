# ADR-0027: A site that answers first, and recipes people and agents can apply

- Status: accepted
- Date: 2026-12-10
- Amends: ADR-0014 (the static site), ADR-0020 (what the page shows), ADR-0013 (the catalogue),
  ADR-0009 (the run manifest, still a draft)

## Context

The site (ADR-0014, ADR-0020) shows everything it knows on every page. The index carries a
layer-by-scenario table per subject and a provenance footer naming every run: 166 KB. A subject
page carries every layer's check matrix, every check's detail and every digest: about 300 KB and
85 tables. The facts are right and traceable, but a reader who asks "what should I use for my
SDK, and how good will it be?" has to add numbers up by eye, and the one answer we do compute
(the verdict) is a line of text among tables.

Two more readers are coming:

- **People** who want the answer at a glance, then the steps to get it, then (rarely) the proof.
- **Coding agents** in other repositories that read a project's `package.json` or
  `requirements.txt`, look each SDK up here, and apply what we measured to instrument the code.
  They need data, not pages: stable, versioned, and precise enough to apply without guessing.

What we measured is more than a score. The catalogue and the manifests already hold, per layer,
the packages and exact versions (the locks, hashed in every manifest), the configuration, how the
process is started, the OBI sidecar's image and configuration; the results say what arrived. A
recipe can be derived from that. Two parts are not data yet: the setup code sits inside the
drivers, mixed with harness checks, and the start command sits in a `case` in `launch.sh`.

Numbers today (rubric 1, three scenarios, capability passes summed):

| Subject | Out of the box (L0) | Verdict | In process best |
| --- | --- | --- | --- |
| openai-python | 0/36 | L3 36/36 (tie with OBI, preference) | L3 |
| anthropic-python | 26/36 | L3 36/36 | L3 |
| anthropic-node | 26/36 | OBI 32/36 | L0 26/36 |
| azure-openai-python | 0/36 | L3 33/36 | L3 |
| bedrock-python | 0/32 | L3 30/32 (conformance over L3-auto) | L3 |
| gemini-python | 0/36 | OBI 27/36 | none passes a check |
| langchain-python | 0/36 | L3 36/36 (tie with OBI, preference) | L3 |
| pydantic-ai-python | 0/36 | OBI 36/36 | L1 32/36 |

## Decision

### 1. Pages: the thing first, then how to get there, then the details

The site leads with what a reader came for: **the thing they want to instrument and how far
they can get with it**. Everything else (which setup, its caveats, the comparison, the proof)
is one step further in.

| Level | Page | Question | Shows |
| --- | --- | --- | --- |
| 1 | `index.html` | How far can I trace my SDK? | The question as the heading, one sentence, then a strip of five steps that explains the measurement (your SDK; a sealed sandbox with a scripted model; its telemetry; checked against the GenAI semantic conventions; the ring, out of the box and with the best setup). Then one bar with a full-width search box and the runtime filter, the ring's legend once, and one card per subject in a grid, sorted by name then runtime: the SDK or framework's name, its runtime and kind ("Provider SDK", "Framework") with a glyph each, and the score ring with one number. Nothing else on a card: no setup name, no flags, no "out of the box" text. |
| 2 | `subjects/<id>/` | How do I get there? | Top: the same thing (name, runtime, package and version) and the ring, large, with a link "How to get there". Then the recipe for the verdict's setup: one sentence ("Out of the box you get 72. With eBPF instrumentation (OBI) you get to 89."), the steps (install, configure, setup file, start, and for OBI the sidecar), caveats inside the step they concern (pre-release next to install; Linux and privileges next to the sidecar). Then what you get and the gaps. Then the details, collapsed: the best in-process setup when the winner runs outside the process, every setup compared, check by check, where the numbers come from. |
| 3 | `subjects/<id>/layers.html` | How do the setups compare? | Checks (rows, by area) by setups (columns), summed over scenarios ("3/3"), symbol and word per cell. |
| 4 | `subjects/<id>/<layer>.html` | What exactly happened? | Today's matrix (checks by scenario, both axes), packages, configuration, per-check detail: expected, observed. |
| 5 | Footer of level 4 | Can I check it? | Provenance as today, per scenario, with evidence bundle links (ADR-0024). |

**Scale.** The start page is built for 50 to 200 subjects: cards wrap in a responsive grid, the
runtime filter is radio buttons styled as chips and filters with CSS alone (`:has()`), and the
search box filters by name, runtime and package name. Search is the one script on the site (ADR-0014, amended 2026-12-10):
inline, about ten lines, no data of its own (it reads the cards' `data-find` attributes, which
are escaped like everything else), and the page works without it (the box is hidden until the
script runs; the filter and the full grid remain). This amends ADR-0014's "no JavaScript" for
this one progressive enhancement; nothing else on any page runs code. The site lists measured
subjects only: no placeholders, no roadmap. A subject is one card; the
same SDK in two runtimes is two adjacent cards (sorting by name groups them), so a reader who
filters to their runtime sees only their cards.

**Layout.** One content container on every page: at most 75rem (1200px) wide, centred, with
responsive side padding (`clamp(1rem, 4vw, 2.5rem)`). The header, the intro, the explainer
strip, the search bar, the grid, the subject page's top, steps, what you get and details all
share its left and right edges. Running prose keeps a readable measure (about 44rem) but starts
at the same left edge. The grid fills columns automatically (cards at least about 16.5rem), so
it shows four columns at 1440px, three at 1024px and one at 390px. The explainer strip is five
tiles in a row on wide screens, two per row below 60rem and a list with the icon on the left
on phones.

**Icons.** Inline SVG, 24px grid, 2px round strokes in `currentColor`, hidden from assistive
technology (the text next to each icon says the same): a glyph per runtime (braces for Python,
a prompt for Node.js) and per kind (a plug for a provider SDK, layers for a framework), one per
area of what you get (spans, call attributes, token usage, errors, metrics, message content,
each in its own muted colour as well as named), one per recipe step (install, configure, setup
file, start, sidecar) and the explainer's five. The paths are Lucide's (ISC licence; the
licence text ships with the site where the paths are inlined, and the "spans" glyph is drawn in
the same style). Never a language's, project's or vendor's logo.

**Look.** Calm, dark by default with a light scheme for `prefers-color-scheme: light`: a warm
near-black background with a soft radial light, raised cards with a hairline ring, one warm
accent used only for what the page is about (the gain on the ring, the score in the lead
sentence), pale chips, a tight-tracked grotesque for headings and a monospace for labels, code
and versions, generous spacing, one entrance (fade up from a little below, out of a slight blur,
staggered, none under `prefers-reduced-motion`). Tokens are generic (`--bg`, `--surface`,
`--fg`, `--muted`, `--accent`, `--chip`, `--ring-base`, `--ring-gain`, `--ring-track`). Fonts:
the mock-up names Radio Canada Big and Geist Mono (both SIL OFL) first in system stacks and
loads nothing; the real site vendors their `.woff2` files with the OFL text, served from the
site itself, never from a font CDN.

Provenance leaves levels 1 to 3; each links down. Level 4 is today's subject page split per
setup. The other rules of ADR-0014 hold on every level: static, everything escaped,
deterministic, works from `file://`, outcomes never by colour alone. Native `<title>` tooltips
on the ring give the counts.

The cards need two facts the results do not carry, added to `subject.toml` as reviewed
catalogue data: `family = { id, title, kind }` (the card's name, for example "Anthropic SDK";
`kind` is `sdk` or `framework`; a test keeps title and kind equal across a family's subjects).
The runtime label comes from the existing `runtime`. So the site now reads the catalogue as well
as the results, and refuses a catalogue entry whose packages or lock digests differ from the
manifests it is shown with.

### 2. The score ring

One number per subject: the **capability score**, the share of capability checks that pass,
summed over the subject's scenarios, the sum ADR-0020 ranks by.

- `percent = round(100 × passed / scored)`, half up, except that it is 100 only when every check
  passes and 0 only when none does (35 of 36 shows 97, 1 of 36 shows 3).
- **Out of the box** is L0's score: the SDK as installed, in an application that runs the
  OpenTelemetry SDK with OTLP export, nothing added for this SDK. That is what every layer's
  driver sets up; the start page's explainer strip says so.
- **Best** is the verdict winner's score (ADR-0020, unchanged).
- The ring: out of the box as a neutral segment from the top, clockwise; `best − out of the box`
  as the accent segment after it (the gain); the rest as a faint track. A 1.4% gap separates the
  segments. Centre: the best score as a percent, nothing else. No words on cards; the legend
  explains the ring once per page, and the `<title>` gives "89 of 100: 32 of 36 checks with the
  best setup. Out of the box: 26 of 36 (72)." The neutral and accent segments differ in
  lightness and hue and pass the colour-vision separation and 3:1 contrast checks in both schemes;
  the number carries the value, so the ring never carries it alone.
- Conformance appears on level 2 and below, never in the ring.

The gain is never negative: the winner has the most capability passes of the compared layers,
L0 is one of them, and every compared layer has the same scored total (not-applicable checks are
per subject). A combined capability-and-conformance number would lose that property (a layer
can win on capability and lose on the sum), so it was not used.

Edge cases (the card stays name, runtime, ring; the subject page says the rest):

| Case | Ring | Subject page |
| --- | --- | --- |
| L0 has no telemetry (5 subjects today) | all gain | "Out of the box you get nothing. With ... you get to 100." |
| The winner is L0 | all neutral, no gain | "It works out of the box: N. Nothing to add." |
| L0 not measured on every scenario | no neutral segment, dashed track | "Out of the box: not measured." |
| No verdict (nothing passes) | empty track, no number | "No telemetry measured in any setup." |
| The winner runs outside the process (OBI) | as usual | the sidecar step says Linux, privileged; the best in-process setup is the first detail ("Without a sidecar: built in, 72"); the JSON carries both recipes |
| The winner adds a pre-release package | as usual | a note in the install step; the score is unchanged |
| Different scored totals (bedrock: 32) | percent | the counts in the `<title>` and on level 2 |

### 3. The recipe

Each subject gets one recipe for the verdict winner and, when that runs outside the process,
one for the best in-process layer (the verdict rule applied without OBI). A recipe is computed
at build time; nothing in it is written by hand.

| Field | Derived from | Checked against |
| --- | --- | --- |
| `install.requires` | the manifest's subject package | the manifest |
| `install.packages` | the layer's direct requirements (`requirements.in`, with the `-r ../L0/requirements.in` it includes, or `package.json` dependencies), minus the subject's package, at the versions the layer's lock resolved. Each is `pipeline` (the application's OpenTelemetry SDK, a per-runtime list in `catalogue.RUNTIMES`), `layer` (what the layer adds) or `app` (other packages the application had, such as `langchain-openai`: shown, not installed), and `pre_release` or not (ADR-0020's test) | the lock's SHA-256 equals the manifest's `lock.sha256` |
| `install.command` | a fixed template per ecosystem over `pipeline` and `layer` packages: `pip install 'a==1' ...`, `npm install --save-exact a@1 ...`; exact pins, so pre-releases install without `--pre` | |
| `env` | the manifest's `layer.config`, verbatim. Values the sandbox chose for the user are marked `substitute` (a fixed table: `OTEL_SERVICE_NAME`); `OTEL_EXPORTER_OTLP_ENDPOINT` is added as wiring the user supplies. The "why" shown next to a variable comes from a fixed glossary of known variables, not from the subject | the manifest |
| `bootstrap` | the layer's setup file, verbatim, and where it goes; or "not needed" with the reason (a zero-code launcher sets the SDK up from the environment) | its SHA-256 in the manifest (new, below) |
| `start` | the layer's start command with `{entrypoint}` for the user's file, and the command it replaces; or, for OBI, the sidecar: image with digest, capabilities, shared PID namespace, Linux only, its configuration without the harness's timing keys and OTLP endpoints, and how the unchanged application starts next to it (`app`) | the manifest (new `layer.start`; the sidecar record exists) |
| `expect` | the winner's results: checks that pass in every scenario they apply to (rubric titles, grouped spans, attributes, usage, errors, metrics), and gaps with outcome, scenarios and the observed note; content capture as the configuration sets it, marked "not scored by rubric 1" | the results |
| `caveats` | flags of the above: pre-release, outside the process, an instrumentation that declined the SDK (ADR-0026), double spans (`span.single` failing) | the results |
| others | every compared layer's counts, rank, the verdict step it lost on, and the checks the winner passes that it does not | the results |
| provenance | dates (manifests), rubric and semantic conventions (results), result digests, evidence bundles and their release (ADR-0024) | the results |

A recipe includes everything the measurement ran, not a minimum: OBI's recipe is L0's
application setup plus the sidecar, because that is what scored 32 of 36 for anthropic-node.

To make `bootstrap` and `start` data, the catalogue changes (Phase 3):

- Each layer declares `start` (for example `opentelemetry-instrument python {entrypoint}`,
  `node --import ./telemetry.mjs {entrypoint}`) and, when it has one, `bootstrap`: a file in the
  subject directory with the plain setup a user would write, nothing harness-specific. The image
  runs the driver through `start`, adding only a fixed per-runtime list of harness flags (`-I`,
  `-P`, `-B`). `launch.sh` goes.
- The driver checks the pipeline the way it checks L3-auto today (installed providers, the
  OpenTelemetry error log), so the export checks leave the setup code.
- The run manifest records `layer.start`, `layer.files` (path and SHA-256 of each bootstrap
  file) and the sidecar's capabilities. The run-manifest schema is a draft (ADR-0009), so the
  fields are added to version 1, optional; results without them get no recipe.

### 4. Machine-readable output

Static files next to the pages, written by the same build, deterministic like them:

    llms.txt
    api/v1/index.json                 canitrace.recipe-index/1
    api/v1/subjects/<id>.json         canitrace.recipe/1
    api/v1/schemas/recipe.json        copies of the packaged schemas
    api/v1/schemas/recipe-index.json

The schemas live in `src/canitrace/schemas/` (`recipe.v1.json`, `recipe-index.v1.json`), drafts
until the site is first published publicly, then frozen like the others (ADR-0009).

**Lookup.** `index.json` maps `ecosystem → package name → [entries]`. Names are normalised as the
ecosystem does: PEP 503 for PyPI (lower case, runs of `-_.` to `-`), exact for npm. One package
can lead to several subjects (`openai` is both openai-python and azure-openai-python); each entry
names its `api` and a `hint` from the catalogue (new optional `lookup.hint`). A
subject may list further names (`lookup.also`, for example `pydantic-ai` for
`pydantic-ai-slim`). Each entry has the measured version and a range:

- `fit: measured` when the project's version equals the measured one;
- `fit: assumed` when it is within `range`: from the measured version up to the next major
  (next minor below 1.0). PEP 440 specifiers for PyPI, npm ranges for npm. An assumption, said so;
- outside the range the entry still answers, with `fit: outside`, and an agent must not apply it
  without asking.

Older versions are never assumed: telemetry often arrives in a minor release (the Anthropic
TypeScript SDK traces since 0.134.0).

**Versioning.** The path's `v1` and the documents' `schema` tags move together. Adding an
optional field is not a new version; anything else is `recipe/2` under `api/v2/`, and the build
keeps writing `v1` for at least one rubric version after. Documents carry no build time (ADR-0014);
their freshness is the measured dates and the rubric version in them.

**llms.txt** (llmstxt.org format) says what the data is, links the index, schemas and the
per-subject files, and gives an agent the procedure: read the manifests; normalise; look up; act
only on `measured` or `assumed`, and report `assumed`; do not add a second SDK where the project
already starts OpenTelemetry, merge instead; replace `substitute` values; tell the user about
every caveat, pre-release packages and out-of-process setups first; cite the subject page.

An MCP server or a skill can come later; it would serve these files, not other data.

## Alternatives not taken

- **Hand-written recipes.** They would drift from what was measured, which is the one thing the
  project promises.
- **A combined score** (capability plus conformance) or a per-scenario average: the gain could go
  negative, and an average weighs scenarios by a choice we do not want to make (ADR-0020).
- **Colouring the ring by score, red to green.** Colour would encode the value twice and fail
  for red-green colour blindness; the number carries the value.
- **A table of SDKs by language on the start page.** Readable at 8 subjects, unmanageable at 50 to
  200 and mostly empty cells; cards with search and a runtime filter scale.
- **The recommended setup, flags and "N out of the box" on each card.** They push the answer to
  "how far can I get" out of view; they live on the subject page, next to the step they concern.
- **Dropping OBI from the verdict.** It changes ADR-0020 for a constraint (Linux, privileges) the
  reader can judge; we show the in-process option next to it instead (decision 1 below).
- **An API service first.** Static files are cacheable, versioned with the site, work offline and
  from `file://`, and need no server to secure.
- **Ranges from each instrumentation's declared support.** The locks do not carry it, and it is
  a claim about versions we did not run.
- **Client-side rendering from the JSON.** The pages stay static and complete without scripts;
  only search is enhanced.

## Consequences

- The start page answers "how far" for every subject at a glance and grows to hundreds of cards
  with search and a filter.
- The site reads the catalogue as well as the results; a catalogue that no longer matches the
  committed results fails the build, as a broken result does today.
- Drivers lose their own SDK setup; every subject is measured again once (Phase 3), and the
  golden pages and outcomes are regenerated in the same reviewed change.
- Agents get exact, verified pins and setup files, and an explicit word when we are guessing
  about their version.
- `family`, `lookup.hint` and `lookup.also` are judgement, kept small and reviewed in the
  catalogue; everything else in a recipe is computed.
- URLs change (`subjects/<id>.html` becomes `subjects/<id>/`); the site is private, so nothing
  outside links to it yet.

## Implementation plan

Small pull requests, each with its tests and golden pages.

1. **This ADR**, the draft schemas, and the mock-up in `docs/design/site-mockup/`: start page,
   the openai-python and anthropic-node pages, their JSON (validates against the schema) and
   the index, all from the committed results. The `telemetry.mjs` it shows is a preview of
   Phase 3, the driver's setup without the export checks.
2. **Levels 1 to 4 without recipes.** `family` in the catalogue; the score module (percent,
   gain, edge cases, unit tests for every row of the table above); design tokens, vendored OFL
   fonts; start page with explainer strip, cards, filter and search; subject page with the ring, verdict, details
   and links; layers page; per-layer pages carrying today's matrices and provenance.
3. **Setup as data.** `start` and `bootstrap` per layer, the shared launcher, drivers checking the
   installed pipeline, the new manifest fields, OBI's harness-only keys listed in
   `runner/obi.py`. Measure every subject again; results in their own pull request.
4. **Recipes on pages.** `canitrace.site.recipe` builds `canitrace.recipe/1` from catalogue,
   locks and results, validated against the schema; level 2 renders it.
5. **Files for agents.** `api/v1/`, schema copies, `llms.txt`, lookup (`lookup.hint`,
   `lookup.also`); tests for normalisation, ranges and `fit`, determinism, and that every link in
   the JSON resolves inside the site.
6. **Later**: an MCP server or skill reading those files.

## Decided with this ADR (2026-12-10)

1. **OBI stays a possible verdict**, by the verdict rule as it is (3 of 8 subjects today). The
   subject page shows the best in-process setup as the first detail, and the JSON carries both
   recipes (`recommended`, `in_process`).
2. **"Assumed" fit** is the same major version from the measured one up, except below 1.0, where
   it is the same minor. Older versions are never assumed.
3. **Curated catalogue fields** `family`, `lookup.hint` and `lookup.also` are accepted, kept small
   and reviewed.
4. **The ring's centre** shows a percent; the counts ("32 of 36") are in its tooltip and on the
   subject page.
5. **One script**, search on the start page, as a progressive enhancement (section 1; ADR-0014
   amended).
6. **Measured subjects only.** No "not measured yet" cards and no roadmap on the site.
