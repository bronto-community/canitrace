# ADR-0029: Setup as data

- Status: accepted
- Date: 2026-12-10
- Amends: ADR-0013 (the catalogue; the driver and the wiring), ADR-0009 (the run manifest, a
  draft), ADR-0021 (the sidecar record; the gate), ADR-0026 (Node.js images), ADR-0027 (Phase 3)

## Context

ADR-0027 derives a recipe per subject from what was measured: what to install, the environment,
the set-up file and how to start the process. Two of these were not data. The set-up code sat in
each driver, mixed with the harness's checks (exporters wrapped to count failed exports, the
service name, the layer dispatch), and the start command sat in a `case` in each subject's
`launch.sh`. Nothing tied either to a run: a manifest named the packages, the lock and the
configuration, but not the code that set up telemetry or the command that started the process.
A recipe built from them would have been a copy, free to drift from what was measured.

## Decision

### Each layer declares how it starts and what it adds

Two fields per layer in `subject.toml`, next to `packages`, `config` and `lock`:

```toml
# subjects/openai-python/subject.toml
[layers.L0]
start = "python {entrypoint}"
bootstrap = "../_shared/python/telemetry.py"

[layers.L3]
start = "opentelemetry-instrument python {entrypoint}"

# subjects/anthropic-node/subject.toml
[layers.L3]
start = "node --experimental-loader=@opentelemetry/instrumentation/hook.mjs --import ./telemetry.mjs {entrypoint}"
bootstrap = "L3/telemetry.mjs"
```

- `start` (required): the command a user starts their application with, `{entrypoint}` for the
  application's own file. Plain words separated by single spaces, no shell.
- `bootstrap` (optional): the telemetry set-up file a user adds. It is plain application code
  that reads its endpoint and service name from the standard environment variables and contains
  nothing of the harness. It lives in the subject directory (`L3/telemetry.mjs`) or, when every
  subject of a runtime uses the same one, in `subjects/_shared/<runtime>/` (L0 and L1 of most
  subjects). The file's name is the name a user gives it.

One file per subject, `subject.toml`, keeps a layer's whole definition in one place; the
bootstrap files sit next to the locks they belong to. The recipe schema (`recipe.v1.json`) needs
no change: `bootstrap.content` and `bootstrap.source` are this file and its record below, and
`start.command` is this string.

### How a bootstrap is loaded

The two runtimes load a set-up file differently, and the catalogue checks the rule per runtime
(`runner/launcher.py`):

- **Node.js** preloads it: `start` names it as `--import ./<file>`, and the image's working
  directory holds it. A layer without a bootstrap names no local file.
- **Python** has no preload flag. The application imports the file first (`import telemetry`),
  and `start` stays `python {entrypoint}`. In the sandbox the driver is the application: the
  runner names the module in `CANITRACE_BOOTSTRAP` and the shared driver module imports it before
  the layer's check runs. The drivers import only the SDK at module level, which neither
  bootstrap depends on, so this is the same as a first import.

pydantic-ai-python has its own L0 bootstrap: its OpenTelemetry SDK is 1.45 (ADR-0013's lock
note), whose logs API is still in private modules. Its L1 bootstrap is its L0 plus
`Agent.instrument_all(...)`; its L2 bootstrap is `logfire.configure()` and
`logfire.instrument_pydantic_ai()`. Node.js layers that add an instrumentation register it in
their own bootstrap (`instrumentations: [new AnthropicInstrumentation()]`), and vercel-ai-node's
L2 bootstrap registers `@ai-sdk/otel`. That is what the drivers did before, moved without change.

### The runner starts what is declared

`launch.sh` goes, and subject images have no entrypoint. The runner derives the subject
container's command from `start` (`runner.launcher.command`): `{entrypoint}` becomes the driver
(`/opt/subject/driver.py`, `/opt/subject/driver.mjs`), and a fixed per-runtime list of harness
flags follows the interpreter: `-I -B` for Python, or `-P -B` when a launcher such as
`opentelemetry-instrument` runs it (its sitecustomize module needs PYTHONPATH, which `-I` would
ignore); none for Node.js. These are the flags `launch.sh` used. The plan passes the command as
`--entrypoint` and arguments, and for layer OBI the gate wraps the same command instead of the
image's entrypoint.

The image gets the bootstrap file, and nothing else, through a build context `setup` that
`canitrace.measure` fills from the layer's declaration; its content counts towards the image's
content tag. Python images put `/opt/subject` on `sys.path` with a `.pth` file, so the isolated
driver can import the shared module and the bootstrap.

### The sandbox gives the service name

`OTEL_SERVICE_NAME=canitrace-driver` joins the sandbox wiring, next to
`OTEL_EXPORTER_OTLP_ENDPOINT`, unless the layer's configuration sets it (the zero-code layers and
pydantic-ai-python's L2 already do, to the same value). The bootstraps set no service name in
code, as a user's would not; the value the evidence carries is the one it carried before.

### Drivers only check

A driver sets up no telemetry. Every layer's check finds the pipeline its set-up installed
(SDK providers that can be flushed), counts the errors the OpenTelemetry loggers report as failed
exports, and checks what the layer is meant to have done (an instrumentation patched, a setting
took effect), as L3-auto's check did already. The wrapped exporters that counted failures go.
One check got weaker: anthropic-node's L3, and openai-node's, which follows it, cannot ask the
bootstrap's instrumentation object whether it is enabled. It checks the SDK's method is patched, or else reads the supported
versions from a disabled instance of its own and goes ahead only when the installed SDK is
outside them, as before.

### Every run records the declared setup

The run manifest (still a draft, so version 1 with optional fields) records:

- `layer.start`: the declared start command, verbatim;
- `layer.files`: the bootstrap's repository path and SHA-256, left out when there is none;
- `layer.sidecar.capabilities`: the capabilities OBI runs with.

`runner/obi.py` lists the keys of OBI's configuration that serve the harness (`log_level`, the
poll interval and minimum process age, the export intervals) and those that are wiring (the
OTLP endpoints); `obi.deployment_config` removes both, which is what a recipe shows.

### Drift cannot pass

- The catalogue refuses a `start` that does not end with `{entrypoint}` or does not run the
  runtime's interpreter, a Node.js `start` that does not load its bootstrap (or loads another
  file), a Python `start` that names a file, a bootstrap outside the subject directory and the
  runtime's shared directory, and an OBI layer whose start or bootstrap differs from L0's.
- The run's command, its environment and its manifest are all computed from the same `RunSpec`,
  which `canitrace.measure` fills from the catalogue. A test plans every layer of every subject
  and checks the subject container runs exactly the declared start.
- A test reads every committed result's manifests and requires `layer.start` to equal the
  layer's `start` and `layer.files` to equal the bootstrap's path and current SHA-256. Changing a
  bootstrap file or a start command without measuring again fails the suite.

### Every subject measured again

The drivers changed for every subject, so every subject and layer was measured again from this
data, three repeats each, and the golden pages regenerated. The verdicts are listed in
`tests/test_site.py`.

## Alternatives not taken

- **A separate file per layer (`L0/setup.toml`).** It would split a layer's definition from its
  packages and configuration, which the catalogue checks together.
- **A Python start command that loads the bootstrap** (`python -c "import telemetry; ..."`, a
  sitecustomize or `.pth` file in the user's environment). None is what a user would write;
  importing the set-up first is what the OpenTelemetry Python documentation shows.
- **Keeping `launch.sh` and checking it against `start`.** Two descriptions of one thing, one
  of them a shell script; the runner can start the declared command directly.
- **The service name in the bootstrap code.** The recipe would carry the harness's value as
  code; as wiring, it is marked as the user's to supply.

## Consequences

- A recipe's `bootstrap` and `start` are read from the catalogue and checked against the
  manifests, as the packages and the lock already are.
- Adding a subject means declaring `start` (and `bootstrap`) for every layer, and a driver that
  only checks. A Node.js subject with only the shared pipeline uses
  `start = "node --import ./telemetry.mjs {entrypoint}"` and
  `bootstrap = "../_shared/node/telemetry.mjs"` for L0, L1 and OBI.
- Editing a shared bootstrap (`subjects/_shared/<runtime>/telemetry.*`) means measuring every
  subject that uses it again.
- Results measured before this ADR have no `layer.start`; none remain.

## Amendment, 2026-12-14: Node.js set-up files flush at exit; content decided in code

Two findings of the eval harness (ADR-0030), where a test repository's own program, not the
driver, ran the set-up files:

- **Flush at exit.** The Node.js set-up files (`_shared/node/telemetry.mjs` and the per-layer
  `telemetry.mjs` of anthropic-node, bedrock-node, openai-node and vercel-ai-node) started the
  SDK and never shut it down. A short-lived program ended before the batch processors' and the
  metric reader's timers fired, and lost everything it recorded: a user copying the recipe into
  a command-line tool would see nothing. Each file now shuts the SDK down when the event loop
  empties (`beforeExit`) and on `SIGTERM` and `SIGINT` (then exits with 143 or 130), waiting at
  most 5 seconds. The drivers flush the global providers and call `process.exit` themselves, so
  `beforeExit` never fires in a measurement and the scores stay; the manifests pin the files'
  SHA-256, so every Node.js layer with a set-up file is measured again (L3-auto has none).
- **Content decided in code.** A recipe's `expect.content` came only from a variable in the
  layer's `config` (`CONTENT_SETTINGS`). pydantic-ai-python's L1 set-up file keeps
  `InstrumentationSettings`' default, and vercel-ai-node's L2 keeps the AI SDK's default telemetry
  options (`recordInputs`, `recordOutputs`); both record prompts and replies, yet their recipes
  said `captured: null` and `instrument.md` did not make the agent ask. A layer may now declare
  `content = { captured, setting }` in `subject.toml` when its set-up file's code decides it;
  the declaration is refused without a set-up file, and the recipe builder refuses it next to a
  variable that decides it as well. It is catalogue data, not part of the run manifest, so no
  measurement changes.

## Amendment, 2026-12-15: content off by default when a recipe applies

In the eval (ADR-0030), pydantic-ai-python's agent changed nothing in five attempts: its recipe
records message content, `instrument.md` said to ask before turning that on and, unattended, to
leave that part out, and the content could not be left out of the set-up file. A declared
`content` with `captured = true` now also carries `off`, the same code that turns recording off
(`InstrumentationSettings(include_content=False)`, checked in pydantic-ai-slim 2.79.0;
`telemetry: { recordInputs: false, recordOutputs: false }`, per call, checked in ai 7.1.4, which
has no global default). The schema and the loader refuse a captured declaration without it. The
recipe's `expect.content.off` carries it, or for a variable that decides content, the
variable's first value that leaves it off. `instrument.md` tells the agent to apply the recipe
with `off` and to tell the user which `setting` turns content on; it no longer asks, since
nothing records content by default, and still never turns content on without asking. The eval's
guard 6 fails any attempt whose telemetry carries the prompt or the reply, and guard 4 lets a
source file gain the `off` setting and nothing else. The measured layers are unchanged and not
measured again: their scores do not depend on content (rubric 1), and the eval's phase B
measures the repository as changed, with content off.
