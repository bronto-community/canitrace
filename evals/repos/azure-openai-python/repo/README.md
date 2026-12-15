# digest

Rewrites a job status line as one plain sentence, with a model deployed on Azure OpenAI.

```sh
pip install -r requirements.txt
export AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com
export AZURE_OPENAI_API_KEY=...
python app.py
```

The program uses the OpenAI SDK's `OpenAI` client on the resource's v1 endpoint
(`$AZURE_OPENAI_ENDPOINT/openai/v1/`).

Settings (environment): `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_API_KEY` (required),
`AZURE_OPENAI_DEPLOYMENT` (the deployment name, default `gpt-5-mini`), `AZURE_OPENAI_MAX_RETRIES`
(default 0: the caller retries) and `AZURE_OPENAI_TIMEOUT` in seconds.

Dependencies are pinned in `requirements.txt`, compiled from `requirements.in` with
`uv pip compile` (the command is in its header).

Tests run offline: `python -m unittest discover -s tests`.
