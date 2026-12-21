# Contributing

Thanks for your interest. canitrace is pre-1.0 and its design is recorded decision by decision in
[`docs/adr/`](docs/adr/). Reading the README and the ADRs for the area you want to change saves
time for everyone.

For anything larger than a small fix (a new subject, a new layer, a change to a check or to how
results are published) please open an issue first, so the approach can be agreed before you
write code.

## Ground rules

- **Every change comes with tests**, and CI must be green.
- **A change to how things are measured, scored or published needs an ADR** in `docs/adr/` (copy
  `0000-template.md`). An accepted ADR is not rewritten; a later ADR or a dated amendment changes
  it.
- **Results are never edited by hand.** They are produced by the harness from stored evidence.
- **Instrumentation is chosen by research into what exists today, never from memory.** See
  [Adding or changing a subject](#adding-or-changing-a-subject).
- **No company or customer details**, anywhere: code, comments, commits, issues, pull requests.
  Give reasons in public terms, for example how widely an SDK is used. No observability backend
  is favoured; configuration uses the standard `OTEL_*` variables (ADR-0007).

## Setup

You need git, [uv](https://docs.astral.sh/uv/) 0.13 or later, and for the sandbox tests and
measuring, Docker with BuildKit (Docker Desktop, or Docker Engine on Linux). uv installs the
Python version in `.python-version` if you don't have it. The harness runs from a git checkout,
not from an installed package.

```sh
uv sync --locked
uv run pre-commit install
```

The pre-commit hooks run `ruff check --fix`, `ruff format`, `pyright` and a denylist check. The
denylist exists only on maintainers' machines; without it the hook passes with a warning.

## Checks and tests

CI runs these on Python 3.13 and 3.14; run them before you push:

```sh
uv run ruff check
uv run ruff format --check
uv run pyright                       # strict mode
uv run pytest -m "not docker"
uv run zizmor --offline .github/workflows/   # if you changed a workflow
```

The full non-Docker suite is slow (about 15 to 20 minutes on CI runners, mostly the site tests).
While you work, run the files you touch, for example `uv run pytest tests/test_catalogue.py`.

Tests marked `docker` build real images and run the sandbox. They are skipped when no Docker
daemon answers; set `CANITRACE_REQUIRE_DOCKER=1` to make that a failure instead.

```sh
uv run pytest -m docker --without-subjects       # the runner and the sandbox itself
uv run pytest -m docker --subject openai-python  # one subject, every layer and scenario
```

Several tests compare output with golden files under `tests/fixtures/golden/`: each subject's
measured outcomes (`measure/<subject>.json`), the scores, the generated site and its recipes.
After a reviewed change to what a subject emits or how anything is scored or rendered, rerun the
failing tests with `CANITRACE_UPDATE_GOLDEN=1` and include the golden diff in your pull request.

## Dependencies

There are two kinds, handled differently.

**The harness's own dependencies** are locked with hashes in `uv.lock`. Change them with `uv add`
or `uv lock`, never by hand, and commit the lock file. Container images used by the runner are
pinned by digest in `src/canitrace/runner/images.Dockerfile`. Dependabot proposes updates to
both, and to GitHub Actions, weekly, after a seven-day cool-down. Nothing is merged
automatically.

**Subject packages** (the SDKs and instrumentations being measured) are measured inputs, so
Dependabot does not touch them. Move them with the refresh tool:

```sh
uv run python -m canitrace.refresh --check            # report drift, change nothing
uv run python -m canitrace.refresh openai-python      # move one subject's pins
```

It takes the newest release that is older than the cool-down (seven days by default,
`--cooldown-days`), not yanked, not deprecated, and not a pre-release unless the pin already is
one. It updates the layers' inputs, regenerates every lock with the same cool-down applied to
transitive packages, updates the versions in `subject.toml`, and restores the subject if any step
fails. Packages tied to the OpenTelemetry SDK pipeline are reported but held: moving them is a
deliberate change by hand. Python locks need only uv; npm, Gradle and the L3-auto bootstrap run
in the pinned images and need Docker.

A moved package changes what is measured, so the subject is measured again before its results
change. CI's weekly drift report lists what has fallen behind.

## Adding or changing a subject

Start from the subject closest to yours in [`subjects/`](subjects/) and the README's
[Add a subject](README.md#add-a-subject) section. Then:

1. **Research the layers on the day.** For each layer, find out what exists today: the SDK's
   own telemetry and options (L0, L1), instrumentation published by its vendor (L2), and
   instrumentation from the OpenTelemetry project (L3). Read the package registries, the
   repositories and the installed source, not memory or old blog posts. Leave out a layer
   nothing exists for. Do not measure deprecated or frozen packages, even if they still install;
   L3-auto is the exception, since it measures the zero-code bundle as shipped.
2. **Record it.** Put the date of the research and its sources in the comments of
   `subject.toml`, as the existing subjects do. Third-party instrumentation is not measured.
3. **Set each layer up as its documentation does**, with default settings unless the layer is
   defined otherwise (L1 turns all of the SDK's own telemetry options on).
4. **Declare what the subject cannot do.** A check in `not_applicable` needs a reason a reviewer
   can verify; it is never inferred from missing telemetry. A scenario the subject has no way to
   run goes in `[[skipped]]` with a reason.
5. **Test it.** The catalogue tests check `subject.toml` against its files and locks. Add a
   Docker test with a golden table, as for the other subjects.
6. **Write it down.** New subjects are recorded in an ADR or an amendment, as the existing ones
   are. A subject that needs a provider API not mocked yet needs a new mock and its own ADR.

When the research is redone and a package is replaced, the subject's results for that layer are
measured again and replace the old ones.

## Results and evidence

Maintainers measure in CI with the `measure` workflow, take in the results, upload the evidence
bundles to the repository's releases and open the pull request. Uploading needs write access, so
contributors don't need to commit results or evidence; say in your pull request what should be
measured again.

## API keys

Measuring never needs a real API key: every call goes to the mock. A few maintainer tools record
real provider responses for the mock's fidelity tests (`tools/record_*.py`); they read keys from
the environment or `~/.config/canitrace/secrets.env`, outside the checkout. Never commit a key or
paste one into an issue.

## Pull requests

- Keep a pull request to one change, with a title that says what it does in the imperative
  ("Add the openai-java subject", "Score cached tokens per turn").
- Say why, and link the issue or ADR.
- If results or goldens change, say which subjects and layers moved and why.

By contributing you agree that your contributions are licensed under the
[Apache License 2.0](LICENSE).

Everyone taking part is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).
