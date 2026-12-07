# Contributing

## Ground rules

- Every change comes with tests. CI must be green: `ruff check`, `ruff format --check`,
  `pyright` (strict) and `pytest`.
- Dependencies are locked with hashes in `uv.lock`. Change them with `uv add` / `uv lock`, never
  by hand, and commit the lock file.
- A change to how things are measured, scored or published needs an ADR in `docs/adr/`
  (copy `0000-template.md`). An ADR is never edited after acceptance; a later ADR supersedes it.
- Results are never edited by hand. They are produced by the harness.
- No company or customer details. Reasons to add or change a subject are stated in public terms.
  Maintainers run a local denylist check in pre-commit.

## Setup

```sh
uv sync --locked
uv run pre-commit install
```
