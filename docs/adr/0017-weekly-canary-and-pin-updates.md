# ADR-0017: Weekly canary and pin updates

- Status: accepted
- Date: 2026-12-08

## Context

ADR-0006 asks for updates of our own pins through Dependabot, with a cool-down and review.
ADR-0008 asks for scheduled runs on an unchanged tree to detect rot within days. ADR-0012
(Deferred) and ADR-0013 (Deferred) left two gaps for F8: Dependabot did not see the image pins in
`runner/images.json` nor the `PYTHON_IMAGE` build argument, and it does not keep the subjects'
locks in step. The `ci` workflow already ran weekly, but a failure only showed as a red run that
nobody is notified of.

What Dependabot reads, checked against its documentation and `dependabot-core` on 2026-12-08:

- **docker**: files whose name contains `Dockerfile` or `Containerfile` (any case) and
  Kubernetes YAML in the configured directory. It parses `FROM` lines with a literal image and
  updates tag and digest together, digest-only refreshes included. It cannot follow
  `FROM ${PYTHON_IMAGE}`, and it does not read JSON.
  <https://github.com/dependabot/dependabot-core/blob/main/docker/lib/dependabot/docker/file_fetcher.rb>
- **uv**: `pyproject.toml` with `uv.lock`, and `requirements.in`/`.txt` pairs compiled by
  `uv pip compile`, hashes included. It updates one lock per directory and one package per update.
  <https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference>
- `cooldown` (`default-days`) is supported by all three ecosystems used here; the per-semver days
  are not supported for docker and github-actions.

## Decision

**Weekly canary.** The `ci` workflow's Monday schedule is the canary: every job (checks, the
sandbox matrix with images built fresh from the pins and locks, the site) on an unchanged main. It
has its own concurrency group, so a push to main does not cancel it. A `canary` job runs after
them on scheduled runs only. If any job did not succeed, it opens one issue titled "Weekly canary
failed" or comments on the open one; when a later run passes, it comments and closes it. It is
the only job with `issues: write`, checks nothing out, runs no repository code and uses no secret
but the run's own token. A manual dispatch runs the same jobs without reporting.

**Image pins move to `runner/images.Dockerfile`**, a never-built file of `FROM
name:tag@digest AS <key>` lines, replacing `images.json`. `pinned_images()` reads it and refuses
any line that is not a full pin. Dependabot's docker ecosystem updates it, grouped in one weekly
pull request. Python minor and major tags are ignored: a new Python minor changes the measured
runtime and is a deliberate change. The subject, mock and probe Dockerfiles keep taking the
reference as `PYTHON_IMAGE`, so this one file stays the single source.

**Dependabot covers** GitHub Actions (one group), the root `uv` project (a development group and a
runtime group) and the image pins, all weekly with a seven-day cool-down. Nothing is auto-merged.

**Subject locks are not given to Dependabot.** They are measured inputs, not our supply chain:
`subject.toml` declares the measured versions and a test keeps them equal to the locks, and every
layer is constrained to L0's pins. A Dependabot update of one lock would fail both checks, and an
update of a measured package changes results, which needs the reviewed rerun of ADR-0013. They
are updated by hand with the commands in each `subject.toml` until a lock-refresh tool exists
(recompile L0, then the other layers, and update the declared versions in one change).

## Consequences

- A broken pin, a yanked package or a retired image shows up within a week as one open issue,
  not a series of red runs.
- Image digests now get reviewed pull requests; CI on that pull request rebuilds every subject
  from the new base.
- A runtime update of the root project still needs `mock_image/requirements.txt` regenerated
  in the Dependabot pull request (`uv export`, see its header); a test fails until it is.
- Subject locks still age silently between hand updates; the lock-refresh tool is open work.
- GitHub disables scheduled workflows after 60 days without repository activity in public
  repositories; the canary then has to be re-enabled.

## Addendum: lock-refresh tool

`tools/refresh_locks.py` now exists (`uv run python -m tools.refresh_locks [--subject ID]
[--check]`, see ADR-0013). The stance above is unchanged: subject locks are still refreshed by
hand, a maintainer runs the tool and re-measures; nothing runs it automatically. `--check` exits
non-zero when a lock would change, so the weekly canary can use it later to report stale locks
without changing any.

## Amendment, 2026-12-09: Node.js

`images.Dockerfile` also pins Node.js (ADR-0026); Node.js subjects take it as `NODE_IMAGE`.
Dependabot ignores its minor and major tags, as Python's: a new minor changes the measured
runtime. npm locks of subjects are not given to Dependabot either, for the reasons above.

## Amendment, 2026-12-16: moving declared versions, and a weekly drift report

`tools.refresh_locks` refreshes what the direct pins pull in, never the pins themselves, so moving
a measured package to a new release was still a hand edit of `subject.toml`, the layers' inputs
and the locks, and nothing said when a subject had fallen behind. `python -m canitrace.refresh
[SUBJECT ...] [--check] [--json] [--cooldown-days N] [--no-bootstrap]` closes both gaps; the
stance above is unchanged: subject locks are not given to Dependabot, and a moved package is a
changed measured input that needs the reviewed research and re-measure of ADR-0013.

**Newest release.** Each registry is asked through its public API on the day: PyPI's JSON simple
index (PEP 691, with PEP 700 upload times and PEP 792 project status), npm's package document,
and Maven Central's `maven-metadata.xml` with the POM of each newer version (its `Last-Modified`
date and any relocation). A release counts when it is older than the cool-down (seven days by
default, as for Dependabot), not yanked, not marked deprecated (a PyPI project status of
deprecated, archived or quarantined; npm's `deprecated`; a Maven relocation) and not a
pre-release, unless the pin already is one (the OpenTelemetry betas such as 1.3b0 or 0.67b1, and
the `-alpha` Java instrumentation). A stable npm pin does not move past the `latest` dist-tag.
Whatever is skipped as deprecated or yanked is named in the output.

**What moves.** The subject's own package and the packages a layer adds move. Three kinds are
reported and held: Python OpenTelemetry packages released together with L0's OpenTelemetry SDK
(their version is the SDK's or its semantic conventions', such as `opentelemetry-distro`), Python
L3-auto's packages (written by `opentelemetry-bootstrap` for L0's pipeline, ADR-0019), and the
application pipeline itself (`catalogue.RUNTIMES`). Moving any of them moves the pipeline in every
layer, which stays a reviewed change by hand: openai-java's comments record an SDK release that
broke the newest instrumentation.

**Writing a refresh** is one change per subject: the new version in each layer's input
(`requirements.in`; every layer's `package.json`; `build.gradle.kts`, on the dependency or on the
same group's BOM released with it), then every lock through `tools.refresh_locks`'s refresh (L0
first, the other layers constrained to L0's pins; L3-auto's bootstrap only when the subject's own
package moved, since only L0 changes its list), then the declared versions in `subject.toml` set
from the new locks, then the subject loaded with every catalogue check. A subject that fails any
step is restored as it was and reported. npm, Gradle and bootstrap run in the pinned images, so
those paths need Docker; Python's locks need only `uv`.

**The cool-down reaches the locks.** What a lock refresh pulls in transitively respects the same
cool-down. For Python, `tools.refresh_locks` adds `--exclude-newer` (now minus the cool-down) to
every `uv pip compile`; a package the locks already hold that is itself newer than that cut-off
(a pin chosen on purpose) gets `--exclude-newer-package NAME=<its upload time + 1 h>`, so it is not
downgraded and the resolve does not fail. The options are removed from the lock's header again, so
a rerun uses a fresh cut-off. For npm it passes `--before=<cut-off>`; an exact pin in a
`package.json` that is newer than the cut-off then fails to resolve, with npm's message. Gradle has
no equivalent: Java locks resolve what the BOMs and the Maven metadata give (not covered).

**`--check`** changes nothing and prints, per subject and package, `pinned -> latest (release
date)`, held packages, releases still in the cool-down and the notes above; `--json` prints the
same as a document. It exits 1 when a package would move or a pin is itself younger than the cool-down (reported as
`too_new`, never moved back automatically) and 2 when a registry could not be read.

**Weekly drift report.** The `ci` workflow's Monday schedule runs two more jobs. `drift` (only
`contents: read`) runs `refresh --check --json` and renders the report; `drift report` (only
`issues: write`, no checkout, no repository code) writes it into one tracking issue, "Subject
drift report", which it opens once and then rewrites: a table of the packages that are behind,
with their roles. Neither opens a pull request or commits. New layers never show up as drift, so
the body ends with a monthly checklist item: research new first-class / OTel-community GenAI
instrumentation for our languages and frameworks; once ticked, it stays ticked for that month.
A `drift` job that cannot read a registry fails, and the canary reports it. A manual dispatch runs
`drift` without writing the issue.

Consequences: a subject behind its registries shows up within a week, without a red run; moving it
is one command and a review. A refreshed subject's committed results no longer match the
catalogue, so the site build refuses them until the subject is re-measured: the refresh and the
new measurement go in one pull request. The pipeline, the image pins (Dependabot) and the research
behind each layer are still moved by hand.
