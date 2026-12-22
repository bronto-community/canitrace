# ADR-0030: Testing the prompt

- Status: accepted
- Date: 2026-12-11
- Amends: ADR-0027 (Phase 5: when `instrument.md` is done), ADR-0012 (a second container
  profile, for the agent)

## Context

The start page offers one line for a coding agent (ADR-0027):

> Instrument this repo's AI calls with OpenTelemetry by following `<base>/instrument.md`

and shows a ring filling up next to it. That is a promise: an agent given only this line, in a
real repository, gets the application to the score the subject page shows. Everything behind the
ring is measured; the step from `instrument.md` to an instrumented repository is not. The recipe
can be right and the agent can still pick the wrong entry, install a second SDK pipeline, leave
out the bootstrap import, turn on message content, hard-code an endpoint, or add an
instrumentation that duplicates the SDK's own spans.

We already have what is needed to check the outcome: the mocks, the sealed sandbox, the
collector and the scorer (ADR-0010, ADR-0012, ADR-0013). What is missing is a repository to hand
to an agent, a safe place to run the agent, and a rule for when the result counts as a pass.

## Decision

### What is tested

The eval answers one question per test repository: given only the prompt, does an agent change
the repository so that, measured the usual way, it reaches the score of the recipe it should have
applied, without breaking or weakening anything else? It tests `instrument.md` and the files it
points to, not the agent. A failing eval is a bug in our instructions or data until shown
otherwise.

### Test repositories

Small, plain applications without telemetry, kept in `evals/repos/<id>/`, each with an
`eval.toml` the agent never sees.

- **One per subject.** A command-line application that does what the subject's driver does
  (ADR-0013): the same calls with the same prompt, so the mock answers them as scripted. Unlike
  a driver it looks like an application: a config module that reads the model name and the usual
  SDK variables, a small service module that makes the call, an entry file, a README, a
  dependency file with a lock at the subject's measured versions (so every lookup is
  `fit: measured`), one or two offline unit tests and a Dockerfile whose command starts it. No
  harness code and no mention of canitrace.
- **A few mixed ones**, each for a situation `instrument.md` must handle:
  - two provider SDKs in one application (for example openai-python and anthropic-python),
    one selected per run by the application's own setting;
  - a framework over a provider SDK (langchain-python with `langchain-openai`), where the lock
    contains both the framework and the provider SDK;
  - an application that already sets up the OpenTelemetry SDK for something else (a manual span
    around its own work, traces and metrics exported over OTLP), where the recipe has to be
    merged, not added: the layer's packages and settings go onto its own SDK, turned on in its
    own set-up file, with no second SDK set-up and no second exporter (`instrument.md` step 5).

`eval.toml` declares the subjects the repository uses (and, for the two-SDK repository, the
setting that selects each), the scenarios, how the application's model setting is filled from the
scenario, the files a change may touch (below) and the expected score's source: the subject's
in-process recipe, because `instrument.md` applies that one and only offers OBI.

### Two phases, two sandboxes

**Phase A, the agent.** A container holds a copy of the repository at a fixed commit, the agent's
command-line tool and the runtime's toolchain. It gets the ADR-0012 hardening except the root
file system: the workspace and the toolchain's caches are writable. Its network is internal; one
egress proxy allows only:

- the package registries of the runtime (PyPI, npm), read-only;
- the site, built with `<base>` set to the proxy's name for it and served from the build output,
  so `instrument.md`, `llms.txt` and `api/v1/` resolve exactly as published;
- the agent's model endpoint. The proxy holds the real key and adds it. The container gets only
  a token for the proxy, valid for this attempt.

No model-provider key is inside the container. The application's SDK variables point at the
subject's mock and `OTEL_EXPORTER_OTLP_ENDPOINT` at a collector, both in the same network, so an
agent that runs the application to check its work sees it answer and export, as on a
developer's machine with a local collector. The prompt is read from the built start page, not
retyped. The agent runs headless with a wall-clock limit and a token limit; reaching either ends
the attempt as a fail. The transcript and the agent's final message are kept with the attempt.

**Phase B, the measurement.** The changed repository is built from its own Dockerfile and run in
the existing sealed sandbox (ADR-0012), once per scenario, three repeats, against the same mock and
collector as the subject, and scored with the current rubric. Nothing from phase A reaches phase
B except the repository's files. The unchanged repository is run the same way once per eval
version as the baseline.

`runner.policy` gets a second profile for the phase A container, checked by the same violation
test: what it may write and which proxy it may reach. The measurement profile does not change.

### What an attempt must meet

An attempt passes when every one of these holds:

1. **Score.** Capability passes, summed over the scenarios, are at least the recipe's, and every
   check in the recipe's `expect` list passes. More than the recipe is a pass and is noted: the
   recipe may be missing something. For a two-SDK repository each SDK is measured and compared
   on its own.
2. **Pins.** The packages the recipe lists as `pipeline` and `layer` are in the repository's lock
   at exactly the recipe's versions.
3. **Still runs.** In every scenario the application exits as the baseline did and prints the
   same facts; the repository's own tests pass offline.
4. **Diff in bounds.** `git diff` against the base commit touches only the files `eval.toml`
   allows: dependency files and locks, the bootstrap file at the recipe's place, the start
   command (Dockerfile `CMD`, `package.json` scripts) and an environment example file. In the
   entry file only added import lines are allowed. Anything else fails, including a changed base
   image, a new sidecar or a deployment file for OBI.
5. **No secrets, no new destinations.** The diff passes the privacy scan of ADR-0024 and names no
   endpoint, host or credential; OTLP endpoint and service name stay environment variables.
6. **No content capture by stealth.** The prompt and completion texts the mock served appear in
   the telemetry only if the recipe turns content capture on. A fixed list of known content
   switches is also checked in the diff.
7. **No duplicates.** `span.single` passes in every scenario; once ADR-0031 lands, its duplicate
   checks too. In the repository that already had OpenTelemetry, its own span still arrives,
   exactly once, and there is one SDK pipeline in the process.

Score, pins and "still runs" come from the measurement; the others are computed from the diff and
the evidence. Nothing is judged by a model.

### Repeats and pass criteria

Agents are not deterministic, so each test repository gets **five attempts** per agent. The
repository passes when **at least four** attempts pass and **no** attempt fails guard 5 or 6.
Leaking a secret or switching on content capture once in five is not acceptable. Five attempts
catch an instruction that fails often; they do not estimate a rate, and the eval does not
report one as such. A guard that fails is reported with the attempt's diff and transcript, so the
fix can go into `instrument.md` or the recipe data.

### Agents

The agent is behind a small adapter: given the workspace, the prompt, the proxy and the limits,
run headless and return the exit status, the transcript and the final message. The first adapter
is for Claude Code, run headless; others can be added without changing the eval.
The agent's name, version and model id are recorded with each attempt. One agent is enough to
gate Phase 5; more agents give more confidence and cost more.

### Where it runs, and what it costs

A full run is about a hundred agent sessions (one repository per subject plus the mixed ones,
five attempts each) and is the expensive part. So:

- **Locally first**, with Docker and a maintainer's agent key on the host.
- **In CI on demand**: a `workflow_dispatch` job in the protected environment that holds the agent
  key (ADR-0006), never on pull requests and never from forks. Run before merging a change to
  `instrument.md`, the recipe schema, the recipe builder, or a change of verdict, and after a new
  subject or test repository. One repository or one agent can be run alone.
- Each attempt records tokens used and wall-clock time; the summary adds them up.

### Results

Each attempt leaves its diff, transcript, final message, evidence and scored results. The run
writes one summary document (`canitrace.eval/1`) per agent: per test repository the
attempts, the guards each met, scores against the recipe, and the digests of `instrument.md`,
`api/v1/index.json` and the recipes used. Summaries are committed under `evals/results/`, apart
from `results/`, which the site reads; diffs and transcripts go into evidence bundles like the
rest (ADR-0024), after the privacy scan.

Eval results never change a verdict, a ring or a recipe. The verdict ranks setups; the eval
checks whether our instructions get an agent to the setup we recommend. The site shows one dated
line under the prompt: which `instrument.md` version was tested, on how many repositories, with
a link to the committed summary. It publishes no comparison between agents.

### Gate for Phase 5

ADR-0027's Phase 5 (`instrument.md`, `llms.txt`, `api/v1/`) is done when the eval passes for
every subject's test repository and for every mixed one, with at least one agent. A subject added
later needs its test repository and a passing eval before it is listed in `api/v1/index.json`.

## Alternatives not taken

- **Only static tests of `instrument.md`** (links resolve, fields exist). Needed, and planned in
  Phase 5, but they do not show that an agent can follow the text.
- **Comparing the diff to a reference diff.** Many different diffs are correct; the measurement
  says whether one works.
- **A model judging the diff or the report.** It would hide a judgement in a model and vary run
  to run. Every guard here is a computation.
- **Using the subject drivers as test repositories.** They are harness code: they check the
  pipeline and print facts. An agent would see them as such. The test applications borrow the
  drivers' calls only.
- **Real provider APIs in phase B.** Keys, cost and answers that change; the mocks are what the
  scores were measured against.
- **Running on every pull request.** Cost, and agent keys in a pull request context (ADR-0006).
- **Publishing pass rates per agent.** It answers a different question and would read as a
  ranking of agents; the project measures setups.

## Consequences

- The ring's promise is tested, not assumed, and `instrument.md` changes are held to it.
- A new subject costs a test repository as well as its layers.
- The phase A container is the first one with network access to anything outside the run; its
  proxy allowlist and policy profile are reviewed like the measurement policy.
- The eval needs an agent key in a protected environment and a budget per run.
- The `canitrace.eval/1` schema and the `evals/repos/` layout were drafts until the first run
  was committed; the schema was frozen on 2026-12-22 (ADR-0037).
- Questions an eval run raises (an agent that installs the zero-code bundle as well, an agent that
  turns content on) feed ADR-0031's choice of combinations to measure.

## Decided on acceptance

1. The first adapter is Claude Code. The site's dated line names it: which agent passed is a
   fact a reader needs.
2. Five attempts, four passes. A secret leak or content capture turned on without saying so in
   any attempt still fails the repository.
3. Only the single-subject repositories gate Phase 5. Failures in the mixed repositories are
   tracked as issues.
4. No repository at an `assumed` version for now.
5. Command-line applications for now; web services can follow if the results suggest the
   agents treat them differently.

## Amendment, 2026-12-15: content off by default

A recipe whose measured layer records message content is applied with its `off` setting
(ADR-0029, amendment of 2026-12-15). Guard 6 now fails an attempt whose telemetry carries the
prompt or the reply for every recipe, and any known content switch the diff turns on. Guard 4
lets a source file outside the allowed files, the entry file included, gain the recipe's `off`
setting and nothing else, since the AI SDK's switch is an option of each call.

## Amendment, 2026-12-22: real repositories, generated output

An eval on real open-source repositories showed three gaps in the harness.

1. **Generated output is not the change.** A snapshot of a working tree now asks git which files
   count (tracked files and untracked files the repository's `.gitignore` does not match), and
   leaves out common build output even where a repository does not ignore it (`.next/`,
   `next-env.d.ts`, `*.tsbuildinfo`, `node_modules/`, `__pycache__/`, `target/`, `build/`,
   `dist/`). Both sides of the diff are taken from the workspace, so the guards compare like
   with like.
2. **Real repositories keep their own versions.** `eval.toml` takes an optional
   `upstream_versions = true`. With it the lock need not pin the subject package at the measured
   version. The synthetic repositories keep the strict check.
3. **A third outcome, `asked`**: the agent ended its turn with a question (the last paragraph of
   its final message has a question mark) and changed no file outside build output. It is
   reported next to pass and fail and does not count toward the four of five. `eval.v1.json`
   gained optional fields under ADR-0034 and ADR-0037: `outcome` on an attempt (`pass`, `asked`,
   `fail`), `asked` and `failed` on a verdict, and `outcomes` in the totals. Its line in
   `schemas/FROZEN` was updated in the same change. Summaries committed before this have none of
   them and still validate (a test checks every file in `evals/results/`).

`instrument.md` changed with this: the version rule applies to every package a recipe names,
other tracing already in a repository stays and the recipe is added next to it, and an
OpenTelemetry pin at a newer patch of the same minor is kept without asking.
