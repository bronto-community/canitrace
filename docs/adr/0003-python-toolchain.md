# ADR-0003: Python toolchain

- Status: accepted
- Date: 2026-12-07

## Context

The harness is glue between containers, a mock model and an analyser, and the analyser is the part
that must be most correct. The prototype was Python. The subjects themselves can be any language;
they run in their own containers.

## Decision

- Python 3.13 or later, tested in CI on every supported minor version.
- [uv](https://docs.astral.sh/uv/) for environments and locking. `uv.lock` (with hashes) is
  committed; CI installs with `uv sync --locked`.
- ruff for lint and format, pyright in strict mode, pytest with strict markers and config.
- Tool versions are pinned in `pyproject.toml`, and pre-commit runs them from the locked
  environment, so each version has one source of truth.

## Consequences

A dependency change is always a visible diff in `uv.lock`. Strict typing costs some annotation
effort and catches mistakes in the analyser before they turn into wrong scores.
