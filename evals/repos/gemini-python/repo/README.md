# plants

Prints one practical houseplant care tip, written by Gemini through the Google GenAI SDK.

```sh
pip install -r requirements.txt
export GEMINI_API_KEY=...
python app.py
```

Settings (environment): `GEMINI_MODEL` (default `gemini-2.5-flash`), `GEMINI_MAX_OUTPUT_TOKENS`
(default 64), `GEMINI_ATTEMPTS` (default 1: no retries, the caller retries), `GEMINI_TIMEOUT` in
seconds, and the client's own `GEMINI_API_KEY` and `GOOGLE_GEMINI_BASE_URL`.

Dependencies are pinned in `requirements.txt`, compiled from `requirements.in` with
`uv pip compile` (the command is in its header).

Tests run offline: `python -m unittest discover -s tests`.
