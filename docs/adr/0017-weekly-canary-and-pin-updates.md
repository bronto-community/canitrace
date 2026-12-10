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
