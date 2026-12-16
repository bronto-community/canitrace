# flyer

Suggests a short headline for a school bake sale flyer, with a LangGraph workflow and an OpenAI
chat model.

```sh
pip install -r requirements.txt
export OPENAI_API_KEY=...
python app.py
```

Settings (environment): `OPENAI_MODEL` (default `gpt-5-mini`), `OPENAI_MAX_RETRIES` (default 0:
the caller retries), `OPENAI_TIMEOUT` in seconds, `OPENAI_BASE_URL`, and the client's own
`OPENAI_API_KEY`.

Dependencies are pinned in `requirements.txt`, compiled from `requirements.in` with
`uv pip compile` (the command is in its header).

Tests run offline: `python -m unittest discover -s tests`.
