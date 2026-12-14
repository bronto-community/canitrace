# captions

Writes a short caption for a photo, with a model on Amazon Bedrock (Converse API) through boto3.

```sh
pip install -r requirements.txt
export AWS_REGION=us-east-1   # and AWS credentials, however you usually provide them
python app.py
```

Settings (environment): `BEDROCK_MODEL_ID` (default `us.amazon.nova-lite-v1:0`),
`BEDROCK_MAX_TOKENS` (default 64), `BEDROCK_MAX_ATTEMPTS` (default 1: no retries, the caller
retries), `BEDROCK_READ_TIMEOUT` in seconds, and boto3's own `AWS_*` variables.

Dependencies are pinned in `requirements.txt`, compiled from `requirements.in` with
`uv pip compile` (the command is in its header).

Tests run offline: `python -m unittest discover -s tests`.
