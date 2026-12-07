# canitrace

**Can I Trace?** If you already use an AI SDK or agent framework, what telemetry do you get from
it, what does each extra package add, and what is coming?

canitrace runs each subject against a scripted mock model inside a sealed sandbox, records
everything that leaves the process (OTLP, network, files, console) and compares it with what the
mock knows really happened.

> **Status: pre-alpha.** The foundations are being built. There are no results yet, and nothing
> here should be cited.

## Principles

- **Reproducible.** Every published result can be regenerated from this repository and its stored
  evidence. Everything a result depends on is pinned and recorded with it.
- **Rerun all the time.** Scheduled runs on an unchanged tree catch rot early.
- **Evidence first.** Measuring and scoring are separate. Scores are a pure function of stored
  evidence, the rubric version and the semantic conventions version.
- **Vendor-neutral.** Standard `OTEL_*` configuration. No backend is favoured.

Decisions and their reasons are recorded in [`docs/adr/`](docs/adr/).

## Development

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync --locked
uv run pre-commit install
uv run pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

[Apache-2.0](LICENSE)
