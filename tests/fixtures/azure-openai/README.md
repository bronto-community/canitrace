# Azure OpenAI fixtures

Fixtures that check the Azure OpenAI chat completions mock against the real API (ADR-0025).

## `chat-completions.schema.json` (fidelity B)

The JSON Schemas of the non-streamed chat completion that `POST /chat/completions` of the Azure
OpenAI v1 API answers with (`AzureCreateChatCompletionResponse`), of its error object
(`AzureErrorObject`), and of every schema they reference, extracted from Microsoft's published
OpenAPI document for the v1 API ("Azure AI Foundry Models Service", `info.version` `v1`).

- Source: <https://github.com/Azure/azure-rest-api-specs/blob/f6c215fb612de6a85e634023c7816be0ae80acfb/specification/ai/data-plane/OpenAI.v1/azure-v1-v1-generated.json>
- Commit: `f6c215fb612de6a85e634023c7816be0ae80acfb` (`main` on 2026-12-09; the file last
  changed in `a6943a926f76b3a2f90371b3466157eddf760e25`, 2026-06-01)
- OpenAPI version: 3.2.0, server `{endpoint}/openai/v1`
- SHA-256 of the file at that commit:
  `9fade08c5d30751828e67fecca63b3800567c802d1d6c4c91bba3d193843f7a8`

The extract is generated, never edited by hand. `tools/extract_azure_openai_schemas.py` takes the
two schemas from the operation's responses (both are inline there, not components) and converts
them as `tools/extract_openai_schemas.py` does: references are rewritten from
`#/components/schemas/X` to `#/$defs/X`, and non-validating annotations (`description`,
`example`, `x-*`, `discriminator`) are dropped. OpenAPI 3.2 schemas are JSON Schema 2020-12, so
no validation rule changes.

What the document says that the mock follows:

- A success has OpenAI's fields plus `prompt_filter_results` (one entry per prompt, with
  `prompt_index` and `content_filter_results`) and, per choice, `content_filter_results`. It
  has no `service_tier`, which OpenAI's own API returns.
- Every response documents one header, `apim-request-id`.
- Authentication: an `api-key` header or an `authorization` header (both `apiKey` schemes), or
  Entra ID (OAuth 2).

Where the document and Microsoft Learn disagree, and what the mock does:

- **Where a prompt's categories sit.** The document types
  `prompt_filter_results[].content_filter_results` as `AzureContentFilterResultForPrompt`, which
  itself has `prompt_index` and `content_filter_results`: read literally, the categories sit one
  level deeper than in Learn's example and in each choice's results. The mock puts them where
  Learn shows them, and the test checks them against the inner schema.
- **Which categories a prompt reports.** That inner schema requires `jailbreak` and
  `indirect_attack` (`{"filtered", "detected"}`); Learn's example shows neither. The mock sends
  both, `false`, as the document requires.

What it does not settle, and where the mock's choice comes from:

- **The error envelope.** The v1 document gives the error object (`code` and `message`
  required, `param`, `type`, `inner_error`) as the whole body. The GA inference document of
  2024-10-21
  (`specification/cognitiveservices/data-plane/OpenAIInference/stable/2024-10-21/inference.json`
  at the same commit, SHA-256
  `8efc665c79a5a5e7d3137d9378da074d9956d042150a1d0a6ffc6ba95cc1bf47`) wraps the same object in
  `errorResponse`, `{"error": {...}}`, which is also what the OpenAI SDK reads. The mock wraps
  it; the test validates the object inside against the v1 document. A recorded error settles it.
- **The content filter categories** of a default deployment: the four of Microsoft Learn's chat
  completions example (`hate`, `self_harm`, `sexual`, `violence`), each
  `{"filtered": false, "severity": "safe"}`
  (<https://learn.microsoft.com/azure/foundry/openai/how-to/chatgpt>).
- **Whether real responses carry `openai-*` headers**, which OBI recognises OpenAI by. The
  document lists none; a 2024 dump of Azure OpenAI response headers by a third party lists
  `apim-request-id`, `x-ms-region`, `x-ratelimit-*`, `x-ms-rai-invoked`, `x-request-id`,
  `x-ms-client-request-id` and `azureml-model-session`, and no `openai-*` one. The mock sends
  `content-type` and `apim-request-id` only. The recorder keeps every response header's name, so
  the first recording checks this.

To regenerate, or to move to a newer commit (update this file to match):

```sh
COMMIT=f6c215fb612de6a85e634023c7816be0ae80acfb
curl -sSfL -o /tmp/azure-v1.json \
  "https://raw.githubusercontent.com/Azure/azure-rest-api-specs/$COMMIT/specification/ai/data-plane/OpenAI.v1/azure-v1-v1-generated.json"
shasum -a 256 /tmp/azure-v1.json
uv run python -m tools.extract_azure_openai_schemas /tmp/azure-v1.json \
  tests/fixtures/azure-openai/chat-completions.schema.json
```

## `recorded/` (recorded-response fidelity)

Real responses, one per scenario, recorded by a maintainer with `tools/record_azure_openai.py`
against their own Azure OpenAI resource, with a `gpt-5-mini` deployment. None is recorded yet;
the tests that compare with recordings skip until there are some.

Put the endpoint and key in the private key file outside the checkout (works from every
worktree), see `tools/secrets_file.py`:

```
echo 'AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com' >> ~/.config/canitrace/secrets.env
echo 'AZURE_OPENAI_API_KEY=...' >> ~/.config/canitrace/secrets.env
uv run python -m tools.record_azure_openai --deployment gpt-5-mini
```

The environment wins over the file. Ids, fingerprints, timestamps, generated text and error
messages are redacted; of the response headers only the names are kept. The endpoint, and so
the resource name, never reaches a recording. What to look for in the first
recording: the header names (any `openai-*`?), the error envelope, the content filter
categories, `model` (deployment name or model with version), and `reasoning_tokens`, since
`gpt-5-mini` is a reasoning model.
