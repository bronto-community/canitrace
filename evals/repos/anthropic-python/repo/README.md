# standup

Prints a one-sentence tip for running a team standup, written by Claude through the Anthropic API.

```sh
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...
python app.py
```

Settings (environment): `ANTHROPIC_MODEL` (default `claude-haiku-4-5`), `ANTHROPIC_MAX_TOKENS`
(default 64), `ANTHROPIC_MAX_RETRIES` (default 0: the caller retries), `ANTHROPIC_TIMEOUT` in
seconds, and the client's own `ANTHROPIC_API_KEY` and `ANTHROPIC_BASE_URL`.

Dependencies are pinned in `requirements.txt`, compiled from `requirements.in` with
`uv pip compile` (the command is in its header).

Tests run offline: `python -m unittest discover -s tests`.
