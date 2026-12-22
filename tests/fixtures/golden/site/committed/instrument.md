# Instrument this repository's AI calls with OpenTelemetry

You are a coding agent. Follow these steps to add OpenTelemetry to the AI SDK and framework
calls in this repository, using the setups canitrace measured. Do what the steps say and nothing
else. This is format version 1: the data is under api/v1/, and llms.txt says what
the numbers mean.

## Rules

- Change only what instrumentation needs: dependency files and their lock, the set-up file and
  the line that imports it, how the process starts, environment settings, and the content `off`
  setting (step 6). Do not refactor, reformat, upgrade or remove anything else. Do not change
  the version of the AI SDK or framework itself, except as step 3 says for a version that was
  not measured.
- Do not turn on recording of prompts and replies (message content) without asking.
- Do not write an endpoint, host, token or key into the repository. The OTLP endpoint and the
  service name stay environment variables.
- Do not add a second OpenTelemetry SDK set-up, a second exporter, or a second instrumentation
  for calls that are already instrumented.
- Do not make up a recipe. Apply only what the data gives, with its exact versions.
- Say what is measured and what is assumed. Never present an assumption as measured.

**Ask** means: ask the user and wait. If nobody can answer (you run unattended), leave that part
out and say so in your report. Ask when:

- a major version is different (step 3, for any package it names), or the version is unknown;
- `hint` and `api` do not tell you which entry the code uses (step 2);
- another package already instruments the same calls, so both would produce duplicate spans, or
  the layer cannot be turned on in the repository's own OpenTelemetry SDK set-up (step 5);
- the repository pins a recipe package at another version (step 3 says what to do with it; an
  OpenTelemetry package at a newer patch of the same minor is not a reason to ask, step 6), or
  two recipes for one process differ (step 6);
- you cannot find how the application starts (step 6).

**Stop** without changing anything when no dependency is in the index, or no entry you found
has an in-process recipe. Then report (step 9).

## 1. Find the AI SDKs and frameworks

Read every dependency file in the repository, subprojects included:

- PyPI: `pyproject.toml`, `requirements*.txt`, `setup.cfg`, `setup.py`, `Pipfile`; locks
  `uv.lock`, `poetry.lock`, `pdm.lock`, `Pipfile.lock`, or requirements files with `==` pins.
- npm: `package.json`; locks `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`.
- Maven: `build.gradle`, `build.gradle.kts`, `pom.xml`; locks `gradle.lockfile`.

Take each dependency's version from the lock. Without a lock, take an exact pin (`==1.2.3`,
`"1.2.3"`). Without either, the version is unknown.

Normalise names before looking them up: for PyPI as PEP 503 (lower case, and every run of `-`,
`_` and `.` becomes one `-`); npm names stay as written; Maven names are `group:artifact`.

## 2. Look them up

Fetch api/v1/index.json and read `packages.<ecosystem>.<name>` (ecosystem `pypi`, `npm` or
`maven`) for each dependency.

- Not there: not measured. Leave it alone and name it in your report.
- Several entries for one name (`openai` on PyPI leads to the OpenAI API and to Azure OpenAI):
  read how the code creates its client and pick by `hint` and `api`. If the code does both,
  take both. Otherwise ask.
- A framework over a provider SDK: if an entry has `family.kind: framework` and the
  framework's recipe (step 4) lists another dependency you found as an `app` package, apply only
  the framework's recipe. Its instrumentation covers those calls. Tell the user that calls made
  with that SDK directly, outside the framework, are not covered.

## 3. Match the version

Compare the dependency's version with the entry. Missing parts count as zero (`2.18` is
`2.18.0`).

This applies to every package the recipe or the subject names, not only the measured SDK. A
framework next to it (`langchain` next to `langgraph`) gets the same rule, against its own
measured version.

- **measured**: equal to `measured_version`. Apply.
- **assumed**: a later release inside `range`: the same major version, or below 1.0 the same
  minor (`basis`). Apply, and tell the user the match is assumed, not measured.
- **outside**: older than `measured_version`, at or above the end of `range`, a pre-release
  other than `measured_version`, or unknown.

Do not stop for a version that differs. Only a different major version needs a question (below 1.0
the minor counts as the major), and so does an unknown version: ask, naming the measured
version. For any other difference, which includes every **assumed** match and an **outside**
version of the same major:

- If moving the dependency to `measured_version` is safe, do it. It is safe when it stays within
  the same major version (below 1.0, the same minor), changes nothing else you were asked to
  keep, and the repository's own tests (step 7) still pass. Use the repository's own package
  manager, and update the lock with it. Tell the user you changed the version.
- Otherwise keep the repository's version and still apply the recipe's packages with their
  exact versions (step 6). Tell the user that the version differs from the one measured, so the
  result may differ.

Name every version that differs, with both versions, in your report (step 9).

## 4. Fetch the recipe and choose it

Fetch the entry's `href`, relative to the index: api/v1/subjects/<subject>.json.

- `recipes` is empty: there is no recipe. Change nothing for this subject.
- `recipes[0].runs` is `in-process`: use `recipes[0]` (`role: recommended`).
- `recipes[0].runs` is `sidecar`: use the recipe with `role: in_process`. If there is none,
  change nothing in the repository for this subject and offer the sidecar (step 8).

## 5. Check what is already there

Search the repository before you change it:

- packages whose name contains `opentelemetry`, and other tracing or observability SDKs that
  record AI calls;
- code that sets up OpenTelemetry (`TracerProvider`, `MeterProvider`, `LoggerProvider`,
  `NodeSDK`, `set_tracer_provider`, `register`), and start commands with
  `opentelemetry-instrument`, or `--import` or `--require` of a set-up file;
- `OTEL_` variables, and the variables in the recipe's `env`;
- if the recipe has an `avoid` list: the packages, settings and start commands each entry
  names.

Then:

- The repository already sets up the OpenTelemetry SDK: keep it, and add no SDK set-up and no
  exporter. Add the recipe's `layer` packages and its `env` settings, and turn the layer on in
  the repository's own set-up, the way the layer's packages document it: call the
  instrumentation's `instrument()` after the providers are set (Python), add it to the SDK's
  `instrumentations` (Node.js), or merge the properties (Java). Do not add the recipe's
  `pipeline` packages, its set-up file, or a start command that sets up an SDK of its own
  (`opentelemetry-instrument`, `--import` of the recipe's set-up file). If the repository's
  set-up leaves out a signal the recipe's `expect` relies on (metrics), say so in your summary.
- Other tracing is already there (Langfuse, LangSmith, another vendor's SDK): leave it in
  place and add the recipe next to it. Say so in your report. Ask only if both would
  instrument the same calls and produce duplicate spans: then ask whether to replace it. Never
  run both on the same calls.
- An `avoid` entry matches: do what the entry says (remove it, or apply its remedy), or ask.

## 6. Apply the recipe

Apply every part, with the values exactly as given. When the repository already sets up the
OpenTelemetry SDK (step 5), install only the `layer` packages, set the `env`, and turn the layer
on in its own set-up as step 5 says, instead of parts 3 and 4.

1. **Install.** Add each package of `install.packages` whose `role` is `pipeline` or `layer`,
   with its `extras`, pinned to exactly its `version`, using the repository's own package
   manager and dependency file, including those marked `transitive: true` (the layer's packages
   bring them in, but only this version was measured). Then update the lock with the same tool;
   never edit a lock by hand. `install.command` shows the same pins as one command.
   Do not add `app` packages: they show what the measured application had. Do not change
   `install.requires`. Pre-release pins stay as they are. If the repository already pins an
   OpenTelemetry package at a newer patch of the same minor than the recipe (`1.30.2` for
   `1.30.0`), keep the repository's pin and do not ask. A different minor or major follows
   step 3.
2. **Environment.** For each item of `env`:
   - `substitute: false`: set it to exactly `value` where the repository sets the process's
     environment when it starts (a Dockerfile `ENV`, a compose file, the start script).
   - `substitute: true`: the user's own value. Add the name, without a value, to the
     repository's environment example file (`.env.example` or the one it has). Never copy the
     measured value. `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_SERVICE_NAME` are always the
     user's.
   - Message content: `expect.content` says whether the recipe records prompts and replies.
     If `captured` is `true`, apply the recipe with `off` instead, so nothing records them.
     Variables (`off_env` lists them): set every one to its value, as the other settings
     above. Code: add its arguments to the call of that name in the set-up file; with no such
     call, add `off` to the options of each AI call in the application, and change nothing
     else there. Add no other content setting.
3. **Set-up file.** If `bootstrap.needed` is `true`, create `bootstrap.file` with exactly
   `bootstrap.content`, plus the content `off` of part 2, next to the entry point
   (`bootstrap.place`). Python: add `import <file name without .py>` as the first import of the
   entry file, and nothing else there. Node.js: `--import ./<file>` is resolved from the
   directory the process starts in; put the file there, or give the path from there in the
   flag. If `bootstrap.needed` is `false`, add no set-up code: the start command sets everything
   up.
4. **Start.** `start.command` replaces `start.replaces`; `{entrypoint}` is the application's
   own entry file. Change every place that starts the application the same way, keeping its
   arguments: Dockerfile `CMD` or `ENTRYPOINT`, `package.json` scripts, `Procfile`,
   `Makefile`, compose files. If a server or runner starts the code (`uvicorn`, `gunicorn`, a
   framework's command), put the recipe's launcher or flags in front of that command the same
   way (`opentelemetry-instrument uvicorn app:app`, `node --import ./telemetry.mjs server.js`).

   Node.js: `--import` loads the set-up file into the Node.js process only. Next.js routes
   and middleware that set `export const runtime = "edge"` run in the Edge runtime, which the
   OpenTelemetry Node.js SDK does not support, so their calls are not covered. Say which
   routes these are (search for `runtime = "edge"`). Do not change a route's runtime without
   asking: removing that line moves the route to the Node.js runtime, where `--import` covers
   it; the other way is Next.js's own instrumentation hook (`instrumentation.ts`, with
   `process.env.NEXT_RUNTIME` choosing the runtime) and, for the Edge runtime, `@vercel/otel`,
   which is not a measured recipe.

One process gets one pipeline. When two recipes apply to the same process, install both
recipes' packages and keep one set-up file and one start command; if they differ in a version,
the set-up file or the start command, ask.

## 7. Check your work

Install the dependencies and run the repository's own tests, if they run offline. Do not call a
model provider and do not send telemetry anywhere to try it out.

## 8. Offer the sidecar

If `recipes[0].runs` is `sidecar` (eBPF instrumentation, OBI), tell the user that it scores
`recipes[0].standing.percent`, against the in-process recipe's `standing.percent` (or nothing,
if there is none). It runs as a privileged container next to the application, on Linux only,
sharing its PID namespace (`start.image`, `start.capabilities`, `start.config`), and it changes
the deployment, not the code. Do not add it unless the user asks for it.

## 9. Report

For each SDK or framework you found, tell the user:

- what you applied: the recipe's `title` and `layer`, and whether the version match is
  measured or assumed; or why you applied nothing;
- every version that differs from the measured one, which you changed to it and which you kept
  (step 3), frameworks next to the measured SDK included;
- other tracing you found and left in place (step 5);
- the telemetry they will get: from `score.out_of_box.percent` out of the box (null: not
  measured) to the applied recipe's `standing.percent`, out of 100; `expect.summary`; each gap
  in `expect.gaps`;
- every caveat in `caveats`, pre-release packages first;
- if today is after the subject's `stale_after`: that the measurement is stale, more than
  90 days old, and the SDK or its instrumentation may have changed since;
- the sidecar, if step 8 applies, and its score;
- if `expect.content.captured` is `true`: that prompts and replies are not recorded, and that
  `expect.content.setting` turns that on;
- what they must set before telemetry arrives: `OTEL_EXPORTER_OTLP_ENDPOINT` (their collector
  or backend, receiving OTLP over HTTP), `OTEL_SERVICE_NAME`, and every other `substitute`
  value;
- the subject page (`links.page`) and the evidence (`links.layers`), both relative to
  the directory this file is in.

Then list the files you changed, and what you left out and why.
