# slogan

Suggests a short slogan for a neighbourhood tool library, with LangChain and an OpenAI chat model.

```sh
pip install -r requirements.txt
export OPENAI_API_KEY=...
python app.py
```

Settings (environment): `OPENAI_MODEL` (default `gpt-5-mini`), `OPENAI_MAX_RETRIES` (default 0:
the caller retries), `OPENAI_TIMEOUT` in seconds, `OPENAI_BASE_URL`, and the client's own
`OPENAI_API_KEY`.

The OpenAI SDK is also listed directly: the application catches its error types, and
langchain-openai resolves to the same version.

Dependencies are pinned in `requirements.txt`, compiled from `requirements.in` with
`uv pip compile` (the command is in its header).

Tests run offline: `python -m unittest discover -s tests`.
