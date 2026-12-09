# ADR-0025: Azure OpenAI through the OpenAI SDK, and whether a layer names the provider

- Status: accepted
- Date: 2026-12-09
- Amends: ADR-0012 (Topology: the mock's network names), ADR-0013 (subjects), ADR-0018 (per-API
  truth)

## Context

Many applications call OpenAI's models on Azure: Azure OpenAI, now part of Azure AI Foundry
Models. From Python they use the same SDK as openai-python, `openai` (3.66.0, 2026-12-07),
pointed at an Azure resource. The wire protocol is OpenAI's chat completions with Azure's
additions, so the SDK, the OpenTelemetry instrumentation and OBI all treat the call as an OpenAI
call. What differs is what the telemetry should say: semconv 1.41.0 has the provider value
`azure.ai.openai` ("Azure OpenAI") next to `openai`. So the question this subject answers,
beyond openai-python's, is whether each layer reports the right provider.

The conventions leave room here. Their note on `gen_ai.provider.name`: "The attribute SHOULD be
set based on the instrumentation's best knowledge and may differ from the actual model provider.
Multiple providers, including Azure OpenAI, Gemini, and AI hosting platforms are accessible using
the OpenAI REST API and corresponding client libraries [...]. The `gen_ai.request.model`,
`gen_ai.response.model`, and `server.address` attributes may help identify the actual system in
use. The `gen_ai.provider.name` attribute acts as a discriminator that identifies the GenAI
telemetry format flavor specific to that provider" (`model/gen-ai/registry.yaml`, v1.41.0).

Facts checked on 2026-12-09 (sources in `subjects/azure-openai-python/subject.toml` and
`tests/fixtures/azure-openai/README.md`):

- **The client.** Microsoft Learn's API lifecycle page: "Starting in August 2025, you can opt
  in to the next generation v1 Azure OpenAI APIs"; with the v1 GA API "`OpenAI()` client is
  used instead of `AzureOpenAI()`" and "`api-version` is no longer a required parameter".
  `base_url` is `https://<resource>.openai.azure.com/openai/v1/` (the `*.services.ai.azure.com`
  form is accepted too; every sample shows `*.openai.azure.com` first). The chat how-to uses
  exactly that, as does the `openai` package's README ("configure the `OpenAI` client with your
  Azure v1 endpoint and pass your deployment name as `model`"). Learn does not call the
  `AzureOpenAI` client legacy; it describes it as the previous way, which needed an
  `api-version` per call. `azure-ai-inference` is "the now-retired Azure AI Inference SDK"
  (Learn's migration page); its README recommends the OpenAI client for Azure OpenAI.
- **Authentication.** The `OpenAI` client sends its key as `Authorization: Bearer <key>` and has
  no Azure special case (`openai/lib/_client_auth.py`). Learn's REST samples send a key as
  `api-key` and an Entra token as `Authorization: Bearer`; the v1 OpenAPI document lists both
  an `api-key` and an `authorization` header scheme. That the key is accepted as a bearer token
  is what Learn's Python samples rely on; a recording will show it.
- **The protocol.** Microsoft publishes the v1 API's OpenAPI document
  (`specification/ai/data-plane/OpenAI.v1/azure-v1-v1-generated.json` in
  Azure/azure-rest-api-specs, OpenAPI 3.2). `POST {endpoint}/openai/v1/chat/completions`
  answers with OpenAI's chat completion plus `prompt_filter_results` and, per choice,
  `content_filter_results`, and no `service_tier`; every response documents one header,
  `apim-request-id`. The request's `model` is a deployment name; the reply's `model` names the
  model that answered.
- **The model.** Microsoft's retirement schedule (2026-11-24): `gpt-5-mini` 2025-08-07 is GA,
  retiring 2027-07-13; `gpt-4.1-mini` and `gpt-4o-mini` are deprecated. Learn's chat how-to
  names "current chat completion models such as `gpt-5-mini` and `gpt-5`".
- **The instrumentation.** The `openai` SDK has no telemetry beyond debug logging.
  `opentelemetry-instrumentation-genai-openai` 1.3b0 lists Azure OpenAI with `azure.ai.openai`
  in its README, but its code sets `gen_ai.provider.name` to `openai` for every call
  (`GenAiProviderNameValues.OPENAI` in `patch.py`, `utils.py` and `response_extractors.py`); it
  reads the host only for `server.address`. The zero-code bundle installs
  `opentelemetry-instrumentation-openai-v2` 2.4b0, which also hard-codes `openai` (as
  `gen_ai.system`) and does not load with openai 3 (ADR-0019).
- **Microsoft's own packages.** `azure-core-tracing-opentelemetry` 1.0.0b13 traces Azure SDK
  clients built on azure-core, which `openai` is not. `azure-monitor-opentelemetry` 1.8.12 is a
  distribution exporting to Azure Monitor; it bundles HTTP and web framework instrumentations
  and nothing for OpenAI. `azure-ai-projects` 2.11.0 has `AIProjectInstrumentor`, experimental
  (`AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true`): it traces Foundry agents and the OpenAI
  Responses and Conversations APIs of clients obtained from a Foundry project, with provider
  `microsoft.foundry`, and does not wrap chat completions.
- **OBI** v1.0.0 recognises OpenAI by an `openai-version`, `openai-organization`,
  `openai-project` or `openai-processing-ms` response header, over HTTP/2 also by a `gpt*`
  model in the body, and then always reports provider `openai` (`span.go`). It has no Azure
  detection by host. `azure.ai.openai` is in its provider value space only for the
  OpenAI-compatible gateway setting (a configured host and port with a provider name), which
  canitrace does not use (ADR-0021). Its operation reader handles Azure's older
  `/openai/deployments/{id}/chat/completions` path, and so the v1 path too.
- **Response headers.** The v1 document lists only `apim-request-id`. No primary source shows
  a real Azure OpenAI response's headers; a 2024 third-party dump lists `apim-request-id`,
  `x-ms-region`, `x-ratelimit-*`, `x-ms-rai-invoked`, `x-request-id`, `x-ms-client-request-id`
  and `azureml-model-session`, and no `openai-*` header.

## Decision

### The subject

`azure-openai-python`: `openai` 3.66.0, the `OpenAI` client with
`base_url=<endpoint>/openai/v1/` and the resource key, one non-streamed
`client.chat.completions.create` to the deployment **`gpt-5-mini`**, `max_retries=0`, expecting
`RateLimitError` for chat.error.

- The v1 client, not `AzureOpenAI` with an `api-version`: it is what Microsoft Learn and the
  SDK's README show today, and it is the same `OpenAI` class openai-python measures, so the two
  subjects differ only in where the call goes. `AzureOpenAI` would send to
  `/openai/deployments/{deployment}/chat/completions?api-version=...` with an `api-key` header;
  if wanted it is its own subject, as it is a different route and client class.
- Chat completions, not the Responses API Learn recommends for new applications: the scenarios
  and the rubric are chat completions for every OpenAI-protocol subject, and comparing the two
  OpenAI subjects needs the same call. The Responses API is a new API document for both.
- Deployment name `gpt-5-mini`, the model's own name, as the portal proposes by default. The
  truth's response model is `gpt-5-mini-2025-08-07`, model and version, which is what the field
  names. `gpt-5-mini` is a reasoning model; the subject sets no `temperature`, so the request is
  valid for it.

### The wiring and the Azure-shaped host

The driver reads `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_API_KEY`, the names Microsoft's samples
use, and builds the client from them in code. The runner sets the endpoint to
`http://canitrace.openai.azure.com:8080` and the key to the usual dummy. Both are reserved, and
so are `AZURE_OPENAI_AD_TOKEN` and `OPENAI_API_VERSION` (read by `AzureOpenAI`), so no layer can
point the SDK elsewhere.

For this API the mock gets a second network alias, `canitrace.openai.azure.com`, next to `mock`
(`runner.plan.mock_aliases`; `--network-alias` was already allowed and repeatable). The question
was whether instrumentations tell Azure from OpenAI by the host. Today none does: the
instrumentation hard-codes `openai` and OBI v1.0.0 detects by headers. A host that looks like
Azure costs one alias and makes the run faithful where it could matter: `server.address` is the
Azure-shaped host in every layer that reports it, as in production, and a later instrumentation
or OBI release that keys off `*.openai.azure.com` is measured fairly without a harness change.
The name is only an alias on the run's `--internal` network: it resolves to the mock inside the
sandbox and nowhere else, and nothing leaves the network.

Plain HTTP on port 8080, no TLS. The real endpoint is HTTPS, but neither the instrumentations
nor OBI look at the scheme or port to name the provider (they read the client's base URL host for
`server.address`, or response headers and paths), and TLS would need a per-run CA in the
subject's trust store, a change to the image for nothing measured. If a detection on scheme
appears, this is redone.

### The mock

`canitrace.mock.azure_openai_chat`, API id `azure.ai.openai.chat_completions` (the conventions'
provider, then the operation, as for the other APIs), a pure core like the others with their
request and reply types, body limit and journal format:

- It serves `POST /openai/v1/chat/completions`. Violations as the OpenAI mock's, with Azure's
  statuses: an unknown route or another deployment is 404, everything else 400 or 413.
- A success is OpenAI's chat completion as the OpenAI mock serves it, without `service_tier`,
  plus `prompt_filter_results` (`prompt_index` 0) and per choice `content_filter_results`, with
  `hate`, `self_harm`, `sexual` and `violence` each `{"filtered": false, "severity": "safe"}`,
  as Learn's example shows, and for the prompt also `jailbreak` and `indirect_attack`
  `{"filtered": false, "detected": false}`, which the v1 document requires. Cached tokens are in
  `prompt_tokens`, as OpenAI reports them; `reasoning_tokens` is 0.
- Errors are `{"error": {"code", "message", ...}}`. The v1 document gives the inner object as
  the whole body; the GA inference document of 2024-10-21 wraps it in `error`, and that is what
  the OpenAI SDK reads. The 429's code is `"429"`.
- Replies carry `content-type` and a fixed, UUID-shaped `apim-request-id` per sequence number,
  and no `openai-*` header: the v1 document lists none and nothing shows that Azure sends one.
  So OBI does not recognise the call as OpenAI. That is the expected result, and the first point
  a recording checks.
- The journal keeps the values of `user-agent` and `x-stainless-*`, as for OpenAI; the key
  (`authorization`, or `api-key`) is recorded by name only.

Fidelity: **A**, the `openai` SDK (dev dependency), set up as the subject is, parses every reply
into the true values, keeps Azure's filter results as extra fields and raises `RateLimitError`.
**B**, every reply validates against the two schemas extracted from the v1 document
(`tests/fixtures/azure-openai/`, generated by `tools/extract_azure_openai_schemas.py`), and a
success has only fields the document describes. **C**, `tools/record_azure_openai.py` records
and redacts responses from a maintainer's own resource, the endpoint and key read like the other
recorders' keys (`tools/secrets_file.py`); none is recorded yet, so those tests skip.

### The truth

`<id>.v1.azure.ai.openai.chat_completions.json`: the OpenAI documents' calls, operation, finish
reasons and token counts; provider **`azure.ai.openai`**; request model `gpt-5-mini`; response
model `gpt-5-mini-2025-08-07`; the OpenAI documents' response ids. Azure reports every value the
rubric asks for: no `unreported`, nothing declared not applicable. The rubric is unchanged;
`call.provider` compares `gen_ai.provider.name` with the truth, which is how a layer that names
the provider `openai` fails.

`openai` is not accepted as an equivalent, although the conventions' note above allows a value
that "may differ from the actual model provider" and calls the attribute a "format flavor"
discriminator. The conventions have a value for exactly this provider, the instrumentation's own
README promises it for Azure OpenAI, and the host every layer reports (`*.openai.azure.com`) is
the instrumentation's "best knowledge". Scoring `openai` as a pass would make the check unable to
tell the two providers apart, which is what it is for. If that reading is rejected in review,
`equivalents` (today only for finish reasons) would need a `provider` member, a schema change,
and an entry in the three documents, and the results would be rescored.

### Layers

- **L0**: the SDK as is, the OpenTelemetry SDK set up by the driver. It emits nothing.
- **L1**: `OPENAI_LOG=debug`, as for openai-python. Nothing reaches OpenTelemetry.
- **No L2.** Microsoft publishes nothing that instruments chat completions on the OpenAI client:
  `azure-core-tracing-opentelemetry` covers azure-core clients only, `azure-monitor-opentelemetry`
  is an exporter distribution with no OpenAI instrumentation, and `azure-ai-projects`' tracing
  is for Foundry agents and the Responses API of a Foundry project's clients, experimental, and
  needs a Foundry project SDK an application on the plain client does not install. Out of scope;
  if Microsoft ships OpenAI chat instrumentation, this is redone.
- **L3**: `opentelemetry-instrumentation-genai-openai` 1.3b0 run zero-code, as openai-python's.
- **L3-auto**: the bundle as shipped; bootstrap lists the same packages as for openai-python.
- **OBI**: L0 with OBI next to it. Its configuration is unchanged: OpenAI payload extraction is
  already on, and OBI has no separate Azure switch.

### Results of a try run on 2026-12-09

Docker Desktop, one repeat per scenario (the docker tests' two repeats agree), capability and
conformance passes out of the scored checks, summed over the three scenarios:

- L3: 33 of 36 and 30 of 33. Everything passes, cached tokens included, except `call.provider`
  in all three scenarios: the span and both metrics say `openai`. `server.address` is
  `canitrace.openai.azure.com`.
- L0, L1, L3-auto and OBI: 0 of 36 and 0 of 33. L3-auto exports only the httpx2 client span
  (`POST`, old HTTP attributes). OBI exports an HTTP client span
  (`POST /openai/v1/chat/completions`, `server.address` the Azure host) and no GenAI span; on
  chat.error its `error.type` is on that span, so the check fails.
- No layer reports `azure.ai.openai`.
- Verdict: L3, decided by capability, runner-up L0 (tied at zero with L1, L3-auto and OBI,
  decided by preference), pre-release.

## Consequences

- canitrace now shows a gap no single-provider subject could: the OpenTelemetry instrumentation
  documents `azure.ai.openai` for Azure OpenAI but reports `openai`, so Azure and OpenAI calls
  are indistinguishable by provider in its telemetry, only by `server.address`. That is worth
  reporting upstream, with this subject as the reproduction.
- OBI's result depends on a fact the mock cannot settle on its own: whether real Azure responses
  carry an `openai-*` header. If a recording shows one, the mock sends it, and OBI is measured
  again (then reporting provider `openai`, so `call.provider` still fails).
- Fidelity C is outstanding until a maintainer records with an Azure resource: header names,
  the error envelope, the content filter categories, the bearer key and `reasoning_tokens` are
  what to check.
- The Azure-shaped alias is a per-API exception in the plan, tested; any other API keeps `mock`
  only.
- Two inconsistencies in Microsoft's v1 OpenAPI document are worth reporting to
  Azure/azure-rest-api-specs: it gives the error object without the `{"error": ...}` envelope the
  GA document and the SDK use, and it nests a prompt's content filter categories one level
  deeper than Learn's example (`prompt_filter_results[].content_filter_results` typed as the
  whole per-prompt result). The fidelity test follows Learn for the nesting and checks the
  categories against the document's inner schema
  (`tests/fixtures/azure-openai/README.md`).
