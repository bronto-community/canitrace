# ADR-0027: Site layout, score ring and recipes for people and agents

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

- **People** who want the answer quickly and then the steps to get there. Few of them will look
  at the proof.
- **Coding agents** in other repositories that read a project's `package.json` or
  `requirements.txt`, look each SDK up here, and apply what we measured to instrument the code.
  They need data rather than pages, stable and versioned, and precise enough to apply as it is.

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

The site leads with what a reader came for: the SDK or framework they want to instrument and how
far they can get with it. Which setup to use, its caveats, the comparison and the proof are one
step further in.

| Level | Page | Question | Shows |
| --- | --- | --- | --- |
| 1 | `index.html` | How far can I trace my SDK? | The question as the heading, one sentence, then one illustration from the visitor's side, before and after: your AI app out of the box, its traces, metrics and logs not sent and its ring nearly empty; the prompt you give your coding agent, word for word, with a "Copy prompt" button (see **The prompt** below); the same app sending traces, metrics and logs, its ring filled. One caption line under it says the reader can also find their SDK below and follow its recipe. Then one bar with a full-width search box and the runtime filter, the ring's legend once, and one card per subject in a grid, sorted by name then runtime: the SDK or framework's name, its runtime and kind ("Provider SDK", "Framework") with a glyph each, and the score ring with one number. Nothing else on a card: no setup name, no flags, no "out of the box" text. |
| 2 | `subjects/<id>/` | How do I get there? | Top: the same thing (name, runtime, package and version) and the ring, large, with a link "How to get there". Then the recipe for the verdict's setup: one sentence ("Out of the box you get 72. With eBPF instrumentation (OBI) you get to 89."), the steps (install, configure, setup file, start, and for OBI the sidecar), caveats inside the step they concern (pre-release next to install; Linux and privileges next to the sidecar). Then what you get and the gaps. Then the details, collapsed: the best in-process setup when the winner runs outside the process, every setup compared, check by check, where the numbers come from. |
| 3 | `subjects/<id>/layers.html` | How do the setups compare? | Checks (rows, by area) by setups (columns), summed over scenarios ("3/3"), symbol and word per cell. |
| 4 | `subjects/<id>/<layer>.html` | What exactly happened? | Today's matrix (checks by scenario, both axes), packages, configuration, per-check detail: expected, observed. |
| 5 | Footer of level 4 | Can I check it? | Provenance as today, per scenario, with evidence bundle links (ADR-0024). |

**Scale.** The start page is built for 50 to 200 subjects: cards wrap in a responsive grid, the
runtime filter is radio buttons styled as chips and filters with CSS alone (`:has()`), and the
search box filters by name, runtime and package name. Search is one of two scripts on the
site, both on the start page (ADR-0014, amended 2026-12-10): inline, about ten lines, no data of
its own (it reads the cards' `data-find` attributes, which are escaped like everything else),
and the page works without it (the box is hidden until the script runs; the filter and the full
grid remain). The other is the prompt's copy button. This amends ADR-0014's "no JavaScript" for
these two progressive enhancements; nothing else on any page runs code. The site lists only
measured subjects, with no placeholders and no roadmap. A subject is one card; the same SDK in
two runtimes is two adjacent cards (sorting by name groups them), so a reader who
filters to their runtime sees only their cards.

**Layout.** One content container on every page: at most 75rem (1200px) wide, centred, with
responsive side padding (`clamp(1rem, 4vw, 2.5rem)`). The header, the intro, the
illustration, the search bar, the grid, and the subject page's top, steps, "what you get" and
details all share its left and right edges. Running prose keeps a readable measure (about 44rem) but starts
at the same left edge. The grid fills columns automatically (cards at least about 16.5rem), so
it shows four columns at 1440px, three at 1024px and one at 390px.

The illustration is HTML, CSS and inline icons, with no image: three panels in a row on wide
screens, stacked with downward arrows below 52rem. It plays once: the prompt appears, then the
signals light up and the ring fills, and after that the signal lines pulse slowly. Under
`prefers-reduced-motion` it shows the end state without motion. Below the grid, a "How we
measure" band (the header's "How it works" links to it) has five numbered steps: your SDK, the
sealed sandbox with a scripted model, its telemetry, the check against the GenAI semantic
conventions, and the ring. The start page starts with what a visitor can do; how we measure
comes after.

**Rhythm.** The page uses three surfaces so it does not read as one run of grey cards. The
before-and-after illustration sits in a hero panel that stays dark in both schemes (it has its
own dark tokens, with AA contrast inside). An accent glow and an accent hairline set it apart. It
has a heading ("One prompt to instrument your app") and a tag chip on each panel. The "before"
app is dim, with dashed signal lines; the "after" app glows and its lines are lit in the accent.
The prompt sits in a terminal-style box with an accent "Copy prompt" button. The grid of cards
sits on the page background. "How we measure" is a full-bleed band in a second background
colour; its five steps are numbered in accent circles joined by a line, horizontal on wide
screens and vertical on phones.

**The prompt.** The illustration's middle panel shows the real prompt a visitor gives their
coding agent, one line, as other tools do:

> Instrument this repo's AI calls with OpenTelemetry by following `<base>/instrument.md`

The instructions live in `instrument.md` (section 4), not in the prompt. The origin is never
hard-coded: the build fills `<base>` from the site's configured base URL, the same value it uses
for `llms.txt` and the API links; the mock-up uses the placeholder `https://canitrace.example`.
The prompt is a selectable `<pre>` (one click selects it all) without JavaScript; the "Copy
prompt" button is hidden until the copy script runs and the browser offers
`navigator.clipboard`, then writes the prompt's text and says "Copied" for a moment, announced
politely to screen readers.

**Icons.** Inline SVG, 24px grid, 2px round strokes in `currentColor`, hidden from assistive
technology (the text next to each icon says the same): a glyph per runtime (braces for Python,
a prompt for Node.js) and per kind (a plug for a provider SDK, layers for a framework), one per
area of what you get (spans, call attributes, token usage, errors, metrics, message content,
each in its own muted colour as well as named), one per recipe step (install, configure, setup
file, start, sidecar), the ones in the start page's illustration (app, signals, terminal, agent)
and the five in "How we measure". The paths are Lucide's (ISC licence; the licence text ships
with the site where the paths are inlined, and the "spans" glyph is drawn in the same style). We
use no language, project or vendor logos.

**Look.** Dark by default, with a light scheme for `prefers-color-scheme: light`. The background
is a warm near-black with a soft radial light; cards are raised with a hairline ring. One warm
accent marks what the page is about (the gain on the ring, the score in the lead sentence).
Chips are pale. Headings use a tight-tracked grotesque, and labels, code and versions use a
monospace. Elements enter once, fading up from a little below out of a slight blur, staggered;
nothing moves under `prefers-reduced-motion`. Tokens are generic (`--bg`, `--surface`,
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
  driver sets up; the "How we measure" band says so.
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

A recipe lists everything the measurement ran, not a minimal set: OBI's recipe is L0's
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
    instrument.md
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

**llms.txt** (llmstxt.org format) says what the data is and what the numbers mean, and links
the index, the schemas, the per-subject files and `instrument.md`.

**instrument.md** is the procedure, written for a coding agent and published at the site root,
where the one-line prompt points. It is versioned with `api/v1/`: it names the fields of format
version 1, changes with them, and an `api/v2/` gets its own. In short, imperative steps: find the
AI SDKs and frameworks in the dependency files (resolved versions from the lock); normalise and
look each up in `api/v1/index.json`; act on `measured`, act on `assumed` and say so (same major,
same minor below 1.0), ask before anything outside the range, and never invent a recipe for an
unmeasured package; apply the in-process recipe (exact versions of `pipeline` and `layer`
packages, `env` with `substitute` values asked for, the bootstrap file at its place, the start
command adapted to the repo's real entry point), merging into an OpenTelemetry SDK the repo
already starts instead of adding a second; offer eBPF (OBI) only as an alternative, a privileged
Linux sidecar and a deployment change; leave message content capture as the recipe sets it and
send nothing to an endpoint the user has not named; then report what the user gets, the gaps,
the caveats (pre-release first), measured or assumed, with links to the subject page and its
evidence.

An MCP server or a skill can come later; it would serve these files, not other data.

## Alternatives not taken

- **Hand-written recipes.** They would drift from what was measured, and the project only
  publishes what it measured.
- **A combined score** (capability plus conformance) or a per-scenario average: the gain could go
  negative, and an average weighs scenarios by a choice we do not want to make (ADR-0020).
- **Colouring the ring by score, red to green.** Colour would encode the value twice and fail
  for red-green colour blindness; the number carries the value.
- **A table of SDKs by language on the start page.** It is readable at 8 subjects but not at 50
  to 200, and most cells would be empty. Cards with search and a runtime filter scale.
- **The recommended setup, flags and "N out of the box" on each card.** They push the answer to
  "how far can I get" out of view; they live on the subject page, next to the step they concern.
- **Dropping OBI from the verdict.** It changes ADR-0020 for a constraint (Linux, privileges) the
  reader can judge; we show the in-process option next to it instead (decision 1 below).
- **An API service first.** Static files are cacheable, versioned with the site, work offline and
  from `file://`, and need no server to secure.
- **Ranges from each instrumentation's declared support.** The locks do not carry it, and it is
  a claim about versions we did not run.
- **Client-side rendering from the JSON.** The pages stay static and complete without scripts;
  only search and the copy button use them.

## Consequences

- The start page shows how far each subject gets, and search and the filter keep it usable with
  hundreds of cards.
- The site reads the catalogue as well as the results; a catalogue that no longer matches the
  committed results fails the build, as a broken result does today.
- Drivers lose their own SDK setup; every subject is measured again once (Phase 3), and the
  golden pages and outcomes are regenerated in the same reviewed change.
- Agents get exact, verified pins and setup files, and are told when a version match is assumed
  rather than measured.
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
   fonts; start page with the before-and-after illustration, cards, filter, search and "How we
   measure"; subject page with the ring, verdict, details and links; layers page; per-layer pages carrying today's matrices and provenance.
3. **Setup as data.** `start` and `bootstrap` per layer, the shared launcher, drivers checking the
   installed pipeline, the new manifest fields, OBI's harness-only keys listed in
   `runner/obi.py`. Measure every subject again; results in their own pull request.
4. **Recipes on pages.** `canitrace.site.recipe` builds `canitrace.recipe/1` from catalogue,
   locks and results, validated against the schema; level 2 renders it.
5. **Files for agents.** `api/v1/`, schema copies, `llms.txt`, `instrument.md`, lookup
   (`lookup.hint`, `lookup.also`); tests for normalisation, ranges and `fit`, determinism, and that every link in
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
5. **Two scripts**, search and copy-the-prompt, both on the start page, as progressive
   enhancements (section 1; ADR-0014 amended).
6. **Measured subjects only.** No "not measured yet" cards and no roadmap on the site.

## Amendment, 2026-12-11: recipes on the pages (Phase 4)

`canitrace.site.recipe` builds each subject's `canitrace.recipe/1` document and validates it;
`recipe` is a document kind, so `canitrace.documents.validate` checks it like the others. The
subject page renders the recommended recipe as steps in place of the setup's facts, and the
in-process recipe inside "Without a sidecar". What this phase settled:

- **Schema.** One optional field, `extras` on an install package (`langsmith[otel]`), so that
  `install.command` installs what the layer's `requirements.in` names. Adding an optional field
  is not a new version (section 4). The schema stays a draft until the site is first published.
- **Set-up files are shown as measured.** Nothing is cut out of them: ADR-0029 moved every
  harness part into the drivers, and the digest a recipe carries must be the one the manifests
  recorded. The build refuses a set-up file that names the harness (a fixed list of words:
  canitrace, driver, sandbox, mock, collector). The harness's other parts never reach a recipe:
  the interpreter flags are added by the runner, the sandbox wiring is not layer
  configuration, and OBI's gate, timing keys and endpoints are removed by
  `obi.deployment_config`.
- **No recipe without a recorded setup.** Runs that did not record `layer.start` and
  `layer.files` (and, for OBI, the sidecar's capabilities) give no recipe; the page then shows
  what the setup adds and its configuration, as before. A recorded setup that differs from the
  catalogue fails the build.
- **Pages write `app.py` or `app.js`** for `{entrypoint}`; the documents keep the placeholder.
  The environment step shows "yours" for wiring and for values marked `substitute`, so the
  sandbox's service name is not on the page; the document keeps it, marked.
- **OBI's configuration is shown as YAML**, keys in the recorded order, with a line naming the
  endpoint keys the user adds.
- **No copy buttons on subject pages.** The two scripts stay on the start page (ADR-0014, as
  amended); the steps are selectable `<pre>` blocks.
- **Not derived yet:** the `instrumentation-declined` caveat. The results do not say that an
  instrumentation declined the SDK; until they do, the caveat is not emitted.

## Amendment, 2026-12-11: files for agents (Phase 5)

`canitrace.site.agents` writes `api/v1/` from the same recipe documents the subject pages
render, and `llms.txt` and `instrument.md` next to them. What this phase settled:

- **One document, two uses.** `api/v1/subjects/<id>.json` is the document the page renders,
  byte for byte the golden recipe; the index is derived from those documents alone. Every
  emitted file is validated (`recipe-index` is a document kind), the schemas are copied to
  `api/v1/schemas/`, and a test resolves every link in the JSON inside the site.
- **Index entries name the family** (`family.id`, `title`, `kind`). With the framework's `app`
  packages in its recipe, an agent can tell a framework over its provider SDK from two SDKs
  (ADR-0031: apply the framework's recipe only).
- **Lookup data.** `lookup.hint` for the two subjects behind PyPI `openai` (openai-python,
  azure-openai-python) and `lookup.also = ["pydantic-ai"]` for pydantic-ai-python. The catalogue
  refuses an `also` name that is not normalised, repeats, or is the package itself.
- **`fit` in code.** `agents.fit` states the version rule `instrument.md` gives (measured;
  assumed for a later release in range; outside for older versions, the range's end, other
  pre-releases and unknown versions); a test holds every PyPI range to it as a PEP 440
  specifier.
- **Origin.** `llms.txt` and `instrument.md` link under `--base-url` when given, relative to the
  site root otherwise; links inside the JSON stay relative, as the schemas say.
- **`instrument.md` asks, or leaves out.** Every point where an agent must not decide alone is
  listed as "ask"; an agent that runs unattended leaves that part out and reports it, so an
  eval run (ADR-0030) never depends on an answer. Values with `substitute: true` go into the
  repository's environment example file without a value; values without go where the process's
  environment is set when it starts. A recipe that would record message content is not applied
  without asking.
- **`avoid` is named before it exists.** `instrument.md` tells an agent to follow a recipe's
  `avoid` list when there is one (ADR-0031); none is emitted until combinations are measured,
  and the schema gains the field then.
- **The schemas stay drafts.** The site is not public yet, and ADR-0030's eval, which decides
  when this phase is done, has not run; both may still change version 1.

## Amendment, 2026-12-17: recipes pin the OpenTelemetry packages a layer brings in

A recipe listed only the layer's direct requirements, so the packages they bring in were left to
their ranges. `opentelemetry-instrumentation-genai-openai==1.3b0` takes any
`opentelemetry-util-genai` from 1.3b0 below 2; util-genai 1.4b0 (2026-12-16,
[#1255](https://github.com/open-telemetry/opentelemetry-python-genai/pull/1255)) records the
token metrics under their new names (`gen_ai.client.inference.usage.*`) and no longer
`gen_ai.client.token.usage`. Anyone following the openai-python L3 recipe from then on got
other telemetry than the one measured, and so did the eval's stub.

- **Rule.** `install.packages` also lists the OpenTelemetry project's packages (lock keys
  starting `opentelemetry-`, `@opentelemetry/`, `io.opentelemetry`) that are in the layer's
  lock but are not declared in its dependency files (requirements, dependencies or platforms),
  and are not in L0's lock at the same version (every one when the subject has no L0): what
  the layer's requirements brought in. They
  are `layer` packages at the lock's version, marked `transitive: true`. A recipe whose layer
  shares L0's lock (L0, OBI) gets none. npm packages nested under another are left out: a
  dependency file cannot pin them.
- **From the lock, not a list.** Which packages they are follows from the locks; only the
  namespace is fixed. That covers util-genai and its equivalents elsewhere (`opentelemetry-
  instrumentation`, and in Java the library instrumentation and `opentelemetry-semconv` an
  autoconfigure module brings in), and a package the layer names itself stays a direct one.
- **Schema.** One optional field, `transitive` (only `true`, left out otherwise). Adding an
  optional field is not a new version (section 4). `instrument.md` says to install these too;
  the subject page names them under the install command. The pins guard (ADR-0030) checks them
  like the other pins, so an agent that lets them drift fails it.

## Amendment, 2026-12-21: public and internal fields, and staleness

ADR-0034 refines **Versioning** above: every property of the two schemas is marked
`x-contract: public` or `internal`; the promise covers public fields, and internal ones may
change within version 1. ADR-0035 adds `stale_after` to the recipe and the index entries and a
"current until" line, and when stale a note, to the subject page.
