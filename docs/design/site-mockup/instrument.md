# Instrument this repo's AI calls with OpenTelemetry

You are a coding agent. The user asked you to add OpenTelemetry to the AI SDK and framework calls
in their repository by following this file. Use the measured recipes published next to it. Links
here are relative to this file. This is format version 1, under `api/v1/`; [llms.txt](llms.txt)
explains what the numbers mean.

## 1. Find the AI SDKs and frameworks

Read the dependency files and take the resolved version from the lock file when there is one:

- npm: `package.json`, `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`. Names are exact.
- PyPI: `pyproject.toml`, `requirements*.txt`, `uv.lock`, `poetry.lock`. Normalise names as
  PEP 503: lower case, runs of `-`, `_` and `.` become one `-`.

## 2. Look each one up

Fetch [api/v1/index.json](api/v1/index.json) and read `packages.<ecosystem>.<name>`.

- Not there: it has not been measured. Say so. Do not make up a recipe.
- Several entries (the `openai` package serves OpenAI and Azure OpenAI): pick by `hint` and by
  how the code calls it.
- Match the version:
  - equal to `measured_version`: **measured**, apply;
  - inside `range`: **assumed**, apply and tell the user it is assumed. The range runs from the
    measured version to the next major (`basis: same-major`); below 1.0 it stops at the next
    minor (`basis: same-minor`), because 0.x minor releases can break compatibility;
  - outside `range`: ask the user before applying anything.

## 3. Apply the recipe

Fetch the subject document (`href`). Use `recipes[0]` if its `runs` is `in-process`. If it is
`sidecar`, use the recipe with `role: in_process` instead, if there is one (no in-process recipe:
apply nothing in code, and offer the sidecar as below).

- Install the `pipeline` and `layer` packages from `install.packages` at exactly the versions
  given, with the repo's own package manager. Do not install the `app` packages: they are what the
  measured app had. Keep the pins of `pre_release` packages and tell the user they are pre-release.
- Set every variable in `env`. Ask for, or leave clearly marked, the values with
  `substitute: true` (service name, OTLP endpoint). Put them where the repo keeps its configuration.
- If `bootstrap.needed`, add `bootstrap.content` as `bootstrap.file` at
  `bootstrap.place`. If not needed, add no setup code.
- Change how the process starts as `start.command` shows, in place of
  `start.replaces`. Find the real entry point (scripts in `package.json`, a `Procfile`,
  `Dockerfile`, `Makefile`, CI or a framework's own runner) and adapt the change to it.

Adapt the recipe to the repo instead of pasting it as is. If the repo already starts an OpenTelemetry
SDK, keep it: add only the `layer` packages and settings, and do not start a second SDK.

If the subject's recommended recipe runs as a `sidecar` (eBPF instrumentation, OBI), tell the user
it scores higher and offer it as an alternative: a privileged container next to the app, Linux only, sharing its PID
namespace (`start.image`, `start.capabilities`, `start.config`). It changes the deployment, not
the code. Do not add it unless the user asks.

## 4. Do not send message content

Prompts and model output are the user's data. Do not turn on message content capture, and do not
send telemetry to any endpoint the user has not named. Keep `expect.content.setting` as the
recipe gives it. If the user wants content recorded, tell them what that sends and where, and let
them switch it on.

## 5. Report back

For each SDK or framework, tell the user:

- which recipe you applied, and whether the match is measured or assumed;
- what they will get (`expect.summary`, `expect.get`) and what is missing (`expect.gaps`);
- every item in `caveats`, pre-release packages first;
- the eBPF alternative, if there is one, and its score;
- links to the subject page (`links.page`) and the evidence (`links.layers`).

Then list what you changed, and what they still have to fill in (the `substitute` values).
