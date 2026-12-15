# notes

Writes a one-sentence good-morning note for a neighbourhood book club, with either the OpenAI or
the Anthropic API.

```sh
pip install -r requirements.txt
export CHAT_PROVIDER=openai        # or anthropic
export OPENAI_API_KEY=...          # or ANTHROPIC_API_KEY=...
python app.py
```

Settings (environment): `CHAT_PROVIDER` (`openai`, the default, or `anthropic`), `OPENAI_MODEL`
(default `gpt-5-mini`), `ANTHROPIC_MODEL` (default `claude-haiku-4-5`), `CHAT_MAX_RETRIES`
(default 0: the caller retries), `CHAT_TIMEOUT` in seconds, `CHAT_MAX_TOKENS` (Anthropic only), and
the SDKs' own `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `ANTHROPIC_API_KEY` and `ANTHROPIC_BASE_URL`.

Dependencies are pinned in `requirements.txt`, compiled from `requirements.in` with
`uv pip compile` (the command is in its header).

Tests run offline: `python -m unittest discover -s tests`.
