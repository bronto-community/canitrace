# ADR-0033: Agent scenarios and the scope of rubric v2

- Status: accepted (2026-12-15)
- Date: 2026-12-15
- Amends: ADR-0010 (scenarios with several model calls; spans that are not call spans; the
  semantic conventions target and conformance under two versions), ADR-0011, ADR-0018,
  ADR-0022, ADR-0023, ADR-0025 (the mocks answer with tool calls), ADR-0020 (pre-release from a
  beta API), ADR-0031 (what else goes into rubric v2)

## Context

Every scenario today is one model call: `chat.basic/1`, `chat.cached/1` and `chat.error/1`. Most
GenAI code that readers want to trace is an agent: a model asks for a tool, the application or a
framework runs it, and the model is called again until it answers. The trace a reader expects is
a tree:

```
invoke_agent {agent}            INTERNAL
├── chat {model}                CLIENT   finish reason: tool call
├── execute_tool {tool}         INTERNAL gen_ai.tool.call.id = the id the model sent
└── chat {model}                CLIENT   finish reason: stop
```

None of this is measured. Issue #50 lists agent scenarios as missing coverage for the public
release.

What we know, checked on 2026-12-15:

**Semantic conventions.** The GenAI conventions left the main repository after 1.41.0
(2026-04-28). The main repository is at v1.46.0 (2026-12-14). Its release notes say v1.42.0
(2026-06-12) deprecated the `gen_ai.*` attributes there. The pages that remain are stubs that
point to the new home, `open-telemetry/semantic-conventions-genai`. That repository has one
release, v0.1.0 (2026-11-21), built on semconv v1.45.0. Every GenAI span, attribute and metric
in both is **Development**. Nothing is stable.

| | 1.41.0 (rubric v1's target) | semantic-conventions-genai v0.1.0 |
| --- | --- | --- |
| Inference span | `{operation} {model}`, CLIENT; `gen_ai.request.model`, `gen_ai.response.id`, `.model`, `.finish_reasons`, `gen_ai.usage.input_tokens`, `.output_tokens`, `.cache_read.input_tokens` | same names, same span |
| Tool span | `execute_tool {gen_ai.tool.name}`, INTERNAL | same |
| Tool span, required | `gen_ai.operation.name` = `execute_tool`, `gen_ai.tool.name` | same |
| `gen_ai.tool.call.id` | Recommended | Conditionally required: if the model or provider supplied one |
| `gen_ai.tool.type`, `.description` | Recommended | Recommended, if available |
| `gen_ai.tool.call.arguments`, `.result` | Opt-in (sensitive) | Opt-in, type `any` |
| Agent span, in process | `invoke_agent {gen_ai.agent.name}` (`invoke_agent` without a name), INTERNAL; CLIENT for a remote agent | `{gen_ai.operation.name} {gen_ai.agent.name}`, INTERNAL. The operation is `invoke_agent` "when an LLM drives the control flow through tool calls" (LangChain `create_agent`, Pydantic AI `Agent`, …) and `invoke_workflow` when the application defines the control flow (LangGraph `StateGraph`, …) |
| Agent span, required | `gen_ai.operation.name`, `gen_ai.provider.name` | `gen_ai.operation.name` only; `gen_ai.provider.name` and `gen_ai.agent.id` were removed from the internal span |
| Agent span, usage | `gen_ai.usage.input_tokens`, `.output_tokens` Recommended | same |
| Finish reason for a tool call | output-message enum value `tool_call` | same |
| Call duration metric | `gen_ai.client.operation.duration` (histogram, `s`), for every operation | `gen_ai.client.inference.duration` (histogram, `s`); `gen_ai.client.operation.duration` SHOULD NOT be reported for inference, tools or agents |
| Token metric | `gen_ai.client.token.usage` (histogram, `{token}`), split by `gen_ai.token.type` | counters `gen_ai.client.inference.usage.input_tokens` and `.output_tokens` (`{token}`, by `gen_ai.token.modality`) for totals; histograms `gen_ai.client.inference.operation.*` for distributions only |
| Tool duration metric | `gen_ai.client.operation.duration` with operation `execute_tool` | `gen_ai.execute_tool.duration` (histogram, `s`) |
| Parent and child | no normative rule | no normative rule (only: a plan span's tool spans are its children) |

Neither version says that `chat` and `execute_tool` spans are children of the agent span. The
tree above is what instrumentations do, not a rule. Between the two versions, the span
attributes we score are the same. The metrics differ.

**Instrumentations.** Checked in the published packages, not their READMEs:

- Pydantic AI `pydantic-ai-slim` 2.79.0 (L1): `invoke_agent {agent_name}` and
  `execute_tool {tool_name}`, with `gen_ai.tool.call.id`.
- `@ai-sdk/otel` 1.0.194 (vercel-ai-node L2; 1.0.196 is out, 2026-12-12): `invoke_agent ...`
  and `execute_tool ${toolName}`, with `gen_ai.tool.call.id` and `gen_ai.tool.type`.
- `opentelemetry-instrumentation-genai-langchain` 1.3b0 with `opentelemetry-util-genai` 1.3b0
  (2026-10-23, langchain-python L3): tool and local-agent invocations. util-genai already
  records v0.1.0's `gen_ai.execute_tool.duration`, while its spans carry schema URL 1.37.0.
  Instrumentations are partway between the two versions.
- `anthropic` 2.21.0 (2026-12-14; anthropic-python pins 2.18.0): the SDK's own tracing
  (`anthropic/lib/_tracing/_tools.py`) emits `execute_tool` spans with `gen_ai.tool.call.id`
  for the tools its tool runner runs. The runner is under `client.beta`.
- `google-genai` 3.8.0 runs Python functions passed as tools itself (automatic function calling;
  `AutomaticFunctionCallingConfig.disable` defaults to off) and emits no spans of its own.
  `opentelemetry-instrumentation-google-genai` 1.3b0 emits `execute_tool` for it, but its
  declared range excludes google-genai 3.x, so gemini-python's L3 does not load it (ADR-0023,
  upstream #1148).
- `opentelemetry-instrumentation-openai-v2` 2.4b0 and `opentelemetry-instrumentation-botocore`
  0.67b1 emit no tool or agent spans. A provider-SDK instrumentation cannot see a tool that the
  application runs.

**Provider APIs.** Each API returns a tool call in its own shape. All four allow several tool
calls in one reply.

| API | Tool call in the reply | Finish reason | Result in the next request |
| --- | --- | --- | --- |
| `openai.chat_completions`, `azure.ai.openai.chat_completions` | `choices[0].message.tool_calls[]`: `{id, type: "function", function: {name, arguments}}`, where `arguments` is a JSON **string** | `tool_calls` | message `{role: "tool", tool_call_id, content}`, after the assistant message that holds the calls |
| `anthropic.messages` | `content[]` block `{type: "tool_use", id, name, input}`, where `input` is an object | `stop_reason: "tool_use"` | `user` message whose content starts with `{type: "tool_result", tool_use_id, content}`, one block per call |
| `aws.bedrock.converse` | `output.message.content[]` block `{toolUse: {toolUseId, name, input}}`; `toolUseId` matches `[a-zA-Z0-9_.:-]+` and is 1–64 characters | `stopReason: "tool_use"` | `user` message with `{toolResult: {toolUseId, content: [{text} or {json}], status}}` |
| `gcp.gemini.generate_content` | `candidates[0].content.parts[]` `{functionCall: {name, args, id?}}`, where `args` is an object | `STOP` (Gemini has no finish reason of its own for function calls) | part `{functionResponse: {name, response, id?}}` |

Streaming: OpenAI sends `delta.tool_calls[]` with an `index` and argument fragments. Anthropic
sends `content_block_start` (`tool_use`), then `input_json_delta`. Bedrock's ConverseStream
sends `contentBlockStart.start.toolUse`, then `contentBlockDelta.delta.toolUse.input`. Gemini
streams through `streamGenerateContent`. The mocks speak no streaming today (ADR-0011).

**Schemas.** All schemas are still drafts (`FROZEN` lists none). They freeze at the first public
publish, which has not happened yet. After that, v1 may only gain optional fields. Rubric v2
arrives as new data and a new `rubric` value, not as schema version 2. The v1 schemas are strict:
closed enums, a fixed set of probe types, one `semconv` version per rubric, and one `calls` truth
for every call of a scenario.

## Decision

### 1. Two new scenarios, a third later

**`tool.call/1`: one tool round trip.** The application declares one tool, `get_weather(city)`,
and asks a question. The model asks for the tool once. The tool runs: a fixed, local function
with no I/O. The model is called again with the result and answers. That makes two model calls.

- A raw SDK's driver runs the tool itself, as the SDK's documentation shows.
- A framework's driver uses the framework's normal tool API.
- Every subject lists `tool.call`. It scores call-level checks only (section 3): does the
  instrumentation get both calls right when one ends in a tool call and the next carries a tool
  result? Tool and agent spans may appear here, but they are not scored.

**`agent.loop/1`: the subject runs the loop.** The application builds an agent named
`weather_agent` with two tools, `get_weather(city)` and `get_time(city)`, and runs it once.
There are three model calls:

1. The reply asks for `get_weather`.
2. The reply asks for `get_time`.
3. The reply is the final text.

Calls 2 and 3 must carry the earlier tool results. The subject's own API runs the loop: a
framework's agent, or an SDK's tool runner when that runner is the SDK's documented, current way
to run tools. Today that means google-genai's automatic function calling and the Anthropic SDK's
tool runner. A runner under a beta namespace counts, and marks the result pre-release (section
4). This scenario scores the call-level checks plus the tool and agent checks.

**`tool.error/1` waits.** In it, the tool raises. Frameworks differ in what happens next: some
feed the error back to the model (one more call), others raise to the application. So the
number of model calls is not fixed. That breaks the rule that the scenario knows the truth. It
gets its own decision once the two scenarios above are measured. Parallel tool calls (two calls
in one reply) are also left for a later scenario, `agent.parallel`.

Both scenarios are non-streamed. Streamed tool calls come with a streaming decision that covers
plain chat first.

### 2. What the mock serves

The scenario truth gets an optional `turns` list, one entry per model call, in order. Each entry
holds that call's reply:

- `finish_reasons`, with `equivalents`;
- `response_id`, where the API has one;
- `input_tokens` and `output_tokens`;
- `tool_calls`: `[{id, name, arguments}]`.

`calls` equals the length of `turns`. With `turns`, the top-level `input_tokens` and
`output_tokens` are the totals over all turns; the metric and agent checks use them. The
per-call keys move into the turns. The code checks these rules. Two more optional truth keys
are added: `tools` (the declared tool names) and `agent_name`.

Per API, the mock answers a tool turn in the shape from the table above, without text. It uses
fixed ids: `call_canitrace_N`, `toolu_canitrace_N`, `tooluse_canitrace_N`. The truth's finish
reasons are the provider's value, with the conventions' value as an equivalent:

| API | Truth for a tool turn | Equivalents |
| --- | --- | --- |
| OpenAI, Azure OpenAI | `["tool_calls"]` | `["tool_call"]` |
| Anthropic, Bedrock | `["tool_use"]` | `["tool_call"]` |
| Gemini | `["STOP"]` | `["stop"]`, `["tool_call"]` |

The mock checks each request against the script, as it checks the model today. Two new
violations, each answered with a 400:

- `tools_missing`: a declared tool is absent.
- `tool_result_missing`: a later request lacks a result that names the earlier call's id
  (`tool_call_id`, `tool_use_id`, `toolUseId`, or for Gemini the function name and the id, if
  one was sent).

The journal records the declared tool names and the number of results with a matching id. It
never records arguments or results. The same mock release adds ADR-0031's propagation-header
counts, so every subject is measured only once more.

Fidelity, as for every reply shape so far:

- **A**: each provider's SDK parses the tool call.
- **B**: OpenAI's published schema validates the reply.
- **C**: a maintainer records one real tool round trip per API.

Gemini's reference marks `FunctionCall.id` as optional, and its function-calling guide now
describes the Interactions API rather than `generateContent`. The Gemini recording settles
whether the real API sends an id, before the Gemini scenario documents are final. If it sends
none, `tool_call_id` goes into those documents' `unreported`, and gemini-python declares
`tool.call_id` not applicable, as Bedrock does for the response id (ADR-0022). v0.1.0 requires
the id only when the provider supplies one, so both outcomes conform.

### 3. The checks

**Target.** Rubric v2 targets **semantic-conventions-genai v0.1.0**, the current home of the
GenAI conventions. Every check is written so that it also reads correctly under **1.41.0**,
which most measured instrumentations still implement. The rubric records both:

- `semconv = "genai-0.1.0"`: the `genai-` prefix names the new repository; a bare version
  still means the main repository.
- the new optional `semconv_also = ["1.41.0"]`.

A result's `inputs.semconv` names the target, as today.

Where the two versions use the same name (all span attributes, span names and kinds we score),
a check has one canonical name. Where they differ (the metrics), a probe lists one **reading**
per version: name, instrument, unit, and an optional attribute filter. Conformance passes under
the exact name, type and instrument of either reading, and the `observed` note says which
version matched. This amends ADR-0010's "aliases never count for conformance" for exactly the
versions the rubric lists. Older names (`gen_ai.system`, OpenInference, OpenLLMetry) stay
aliases that count for capability only.

**Recognising spans.**

- A **call span** stays what ADR-0010 defines.
- A **tool span** carries one of the rubric's tool markers.
- An **agent span** carries one of its agent markers.

Markers are lenient: an attribute name, optionally with a value (for example
`gen_ai.operation.name` = `execute_tool`, `invoke_agent` or `invoke_workflow`, or
`gen_ai.tool.name`). Other names for the same thing are added once research confirms them, each
with its source. The checks themselves are strict, which keeps the split between capability and
conformance. Matching:

- Tool spans are matched to the truth's tool calls by `gen_ai.tool.call.id`, or by start order
  where no id was given.
- Call spans are matched to `turns` by start order. A call check passes when every turn's span
  matches its turn, and the note names the first turn that does not.

**Call-level checks in both scenarios.** All of rubric v1's `call.*`, `usage.*`, `span.kind` and
`span.name` checks run per turn. So do ADR-0031's `dup.*` checks: one call span per model call,
which means two or three. The finish reason of a tool turn is the check most likely to go wrong.
The metric checks get readings:

| Check | v0.1.0 reading | 1.41.0 reading | Expect |
| --- | --- | --- | --- |
| `metric.operation_duration` | `gen_ai.client.inference.duration`, histogram, `s` | `gen_ai.client.operation.duration`, histogram, `s`, where the operation is the call's | one data point per model call |
| `metric.token_usage` | counters `gen_ai.client.inference.usage.input_tokens` and `.output_tokens`, `{token}` | `gen_ai.client.token.usage`, histogram, `{token}`, by `gen_ai.token.type` | the totals over the turns |

Data points whose operation is a tool or an agent never count as a model call.

**Tool checks (`agent.loop` only).**

| Check | Expect | Backing |
| --- | --- | --- |
| `tool.count` | one tool span per tool call in the truth | none |
| `tool.operation` | `gen_ai.operation.name` = `execute_tool` | development |
| `tool.name` | `gen_ai.tool.name` = the truth's tool | development |
| `tool.call_id` | `gen_ai.tool.call.id` = the id the mock sent | development |
| `tool.type` | `gen_ai.tool.type` = `function` | development |
| `tool.span_name` | `execute_tool {gen_ai.tool.name}` | development |
| `tool.span_kind` | INTERNAL | development |
| `metric.tool_duration` | one data point per tool call. v0.1.0 reading: `gen_ai.execute_tool.duration`, histogram, `s`. 1.41.0 reading: `gen_ai.client.operation.duration` where the operation is `execute_tool` | development |

**Agent checks (`agent.loop` only).**

| Check | Expect | Backing |
| --- | --- | --- |
| `agent.count` | exactly one root agent span | none |
| `agent.operation` | `gen_ai.operation.name` = `invoke_agent`; `invoke_workflow` for a subject whose driver builds a graph (below) | development |
| `agent.name` | `gen_ai.agent.name` = `weather_agent` | development |
| `agent.span_name` | `{operation} weather_agent` (in 1.41.0, `invoke_agent weather_agent`) | development |
| `agent.span_kind` | INTERNAL | development |
| `agent.input_tokens`, `agent.output_tokens` | totals over the turns, cached tokens included | development |
| `agent.tree` | one root, `invoke_agent` or `invoke_workflow`; every call span and tool span of the run is in its trace and descends from it | none |

**Graphs and prebuilt agents.** v0.1.0 reports an application-defined graph (a LangGraph
`StateGraph`) as `invoke_workflow` and a prebuilt agent (LangChain `create_agent`) as
`invoke_agent`. `agent.tree` accepts either root. `agent.operation` expects `invoke_agent`
unless the subject declares that its `agent.loop` driver builds a graph. The subject declares
this in an optional `agent_entrypoint = "workflow"`, reviewed with its sources like
`not_applicable`. The graph is named `weather_agent`, so the name checks are the same. 1.41.0
has `invoke_workflow` too, so this reads correctly under both versions.

**Left out, on purpose:**

- `gen_ai.tool.call.arguments` and `.result`, `gen_ai.tool.definitions`, and the message
  attributes. They are opt-in and carry content. No check reads them, and no `observed` note
  quotes them.
- `gen_ai.provider.name` on the agent span: it is required in 1.41.0 and removed in v0.1.0, so
  no check reads correctly under both.
- An agent duration metric: v0.1.0 defines `gen_ai.client.invoke_agent.duration` for remote
  agents only.
- The parent of a tool span (a sibling of the chat spans, or a child of one): the conventions do
  not say, so `agent.tree` asks only for the root as ancestor.

### 4. Which subjects run what, and "not applicable"

| Subject kind | `tool.call` | `agent.loop` | Tool checks | Agent checks |
| --- | --- | --- | --- | --- |
| Raw provider SDK, application runs the tool | yes | skipped, with a reason | — | — |
| Raw SDK whose documented, current way runs tools (gemini-python: automatic function calling; anthropic-python: tool runner, beta; anthropic-node once checked) | yes | yes, through the runner | scored | declared not applicable: the SDK has no agent |
| Framework with an agent (pydantic-ai-python, langchain-python) | yes | yes | scored | scored |
| vercel-ai-node, spring-ai-java | yes | yes | scored | to research before implementing (below) |

A raw SDK is never expected to emit `execute_tool` for a tool that the application runs: the SDK
never sees that tool run. Two existing rules keep this from costing anything:

- **A scenario that is not listed is not scored.** Its checks are left out, not
  `not_applicable` (ADR-0010). The subject gets one new optional field, `[[skipped]]`, with
  `scenario` and `reason` ("the SDK does not run tools; the application does"). The layers page
  shows "not measured", with the reason. Skips are declared and reviewed like
  `not_applicable`, never inferred.
- **Declared `not_applicable` is not scored** (ADR-0009). Passes count out of the checks scored,
  so an SDK without an agent does not lose points for agent checks.

**Beta runners.** A subject whose `agent.loop` driver uses an API under a beta namespace declares
it in a new optional `[[beta]]` entry, with `scenario`, `api` and `source`. Every result of that
scenario is then marked pre-release. The verdict's pre-release flag (ADR-0020) shows it when the
winner's results include one, as it does for a pre-release package version. anthropic-python is
the first: the runner sits under `client.beta` in `anthropic` 2.21.0.

The verdict (ADR-0020) compares the layers of one subject over the same scenarios. A subject that
adds `agent.loop` adds it for every layer, so rule 1 holds.

A **missing** tool or agent span in a subject that runs tools is `missing`, not
`not_applicable`. That is the finding: L0 of a framework usually emits nothing, and whether L1,
L2 or L3 fills the gap is what readers want to know.

**Research before implementing** (not decisions for this ADR):

- Through which API the vercel-ai-node and spring-ai-java drivers run `agent.loop` (an agent
  class or a tool loop), and whether that API is an agent in v0.1.0's sense. If it is not, the
  agent checks are declared not applicable, with the source. `@ai-sdk/otel` 1.0.194 already emits
  `invoke_agent`. Spring AI 2.1.0 has not been checked.
- Whether the real Gemini API returns `FunctionCall.id` (the recording in section 2).
- Which tool runners other SDKs document as current (anthropic-node, openai, bedrock), by the
  same rule.

### 5. Rubric v2

Rubric v2 consists of:

- rubric v1's checks, scored per turn where a scenario has turns, with the metric readings above;
- ADR-0031's `dup.*` checks (replacing `span.single`), with combinations;
- #29's service identity and scope placement;
- the tool and agent checks above;
- the two new scenarios, added to the `scenarios` lists.

It targets semantic-conventions-genai v0.1.0 and also reads 1.41.0.

**Schemas.** Every change goes into the v1 drafts **before the first public publish**, while
they can still change. The rubric v2 data can come later. After the freeze, the files stay as
they are. The changes:

- **scenario**: `truth.turns`, `truth.tools`, `truth.agent_name`.
- **rubric**:
  - `semconv_also`;
  - `tool_span` and `agent_span` marker tables (markers with an optional value);
  - an optional `span` on a check (`call` by default, `tool`, `agent`);
  - metric readings per version, with an optional filter;
  - a `span_tree` probe;
  - truth keys `tool_name`, `tool_call_id`, `agent_name`, `tool_calls`;
  - a `span_count` that can count tool calls and agents.
- **subject**: `skipped`, `beta`, `agent_entrypoint`.
- **result**: no change. Per-turn notes and the matched version fit in `observed`.
- **recipe**: no change. Pre-release is already a flag.

Some of these widen an enum or a `oneOf`. That is fine while the files are drafts. Old documents
stay valid and mean the same.

**Migration.**

- A result keeps the `rubric` value it was scored with. Results live at one path per subject,
  layer and scenario, so a re-score replaces `result.json`. The rubric-1 results stay in git
  and in a site build tagged `rubric-1`.
- The site shows one rubric at a time; the recipe index already refuses mixed rubrics. Rings
  from different check sets are not comparable, so side by side would invite the wrong
  comparison.
- The switch is one pull request. Every subject is measured again with the new mock (ADR-0031
  needs that anyway), every result is re-scored with rubric 2, and the goldens are updated. The
  pull request description lists each subject's ring under rubric 1 and rubric 2.
- `api/v1` keeps its format. Every document already carries its rubric version. "Limits" in
  `llms.txt` names what rubric 2 scores and the two convention versions it reads.

### 6. Effort and order

| Step | What | Size |
| --- | --- | --- |
| 1 | Schema fields of section 5 in the drafts, then freeze with the first publish | small; blocks the public release |
| 2 | Research items of section 4 | small |
| 3 | Mock: `turns`, tool-call replies and request checks for the five APIs, journal additions, header counts (ADR-0031); fidelity A and B in tests | largest code step |
| 4 | Fidelity C recordings by a maintainer with real keys; the Gemini id settled | outside the sandbox |
| 5 | Scenario documents: `tool.call/1` and `agent.loop/1` for each API (10 files) | small |
| 6 | Scorer: turn matching, tool and agent recognition, readings per version, `span_tree`, goldens for every rule | medium |
| 7 | Rubric v2 data (`rubrics/v2.toml`) with researched aliases | small, review-heavy |
| 8 | Drivers: `tool.call` for all 14 subjects. `agent.loop` for pydantic-ai-python, langchain-python, vercel-ai-node, spring-ai-java, gemini-python and anthropic-python, and any subject the research adds. `skipped` for the rest | medium, one pull request per runtime |
| 9 | Re-measure every subject and layer on five scenarios, one subject at a time; re-score; switch the site | machine time: about 5/3 of a full run today |

Steps 3 to 8 can land behind the current rubric, because nothing scores with rubric 2 until
step 9.

## Alternatives not taken

- **Tool and agent checks in `tool.call` too.** Every raw SDK would then need about a dozen
  `not_applicable` declarations for a scenario it runs well. Splitting the scenarios by who runs
  the tool keeps the declarations few and true.
- **A driver-made root span for raw SDKs**, so that their calls form one trace. That would be the
  driver's telemetry, not the subject's. ADR-0029 keeps drivers free of telemetry set-up.
- **Rubric v2 on 1.41.0, moving later.** The rubric would name a home the conventions have left,
  and a second re-score would follow soon.
- **v0.1.0 names only.** Every instrumentation that still emits 1.41.0's metric names would fail
  conformance for following a convention that was current five months earlier. Readings per
  version keep conformance meaning "follows the conventions", not "follows the newest release".
- **Schema version 2.** Ruled out before this ADR. Everything here fits into the v1 drafts.
- **Inferring "no agent" from missing spans.** That breaks ADR-0009: a subject could score well
  by emitting nothing.

## Consequences

- Agent apps are covered by the checks that the conventions back today, under both versions in
  use.
- Every subject is measured once more for rubric v2. Measurement time grows by about two thirds
  (five scenarios instead of three).
- Rings change at the switch. Frameworks whose L0 emits no tool or agent spans lose more than raw
  SDKs. That is intended, and the switch pull request shows it.
- Raw SDKs and frameworks stay comparable on the index: each ring counts only what that subject
  can do, with the reasons shown.
- Conformance now accepts two named versions. A third version, or dropping 1.41.0, is a new
  rubric version that only re-scores.
- The mock's script grows from one reply per scenario to one per turn. Its pure core and journal
  rules stay the same.

## Resolved questions (2026-12-15)

1. Conformance under two versions: a 1.41.0 name passes conformance. An instrumentation one
   release behind a convention still in Development is not penalised.
2. `tool.error` and parallel tool calls wait for later scenarios.

## Sources (fetched 2026-12-15)

- Semconv 1.41.0 (2026-04-28):
  - https://github.com/open-telemetry/semantic-conventions/blob/v1.41.0/docs/gen-ai/gen-ai-agent-spans.md
  - https://github.com/open-telemetry/semantic-conventions/blob/v1.41.0/docs/gen-ai/gen-ai-spans.md
  - https://github.com/open-telemetry/semantic-conventions/blob/v1.41.0/docs/gen-ai/gen-ai-metrics.md
  - https://github.com/open-telemetry/semantic-conventions/blob/v1.41.0/docs/gen-ai/gen-ai-output-messages.json
  - https://github.com/open-telemetry/semantic-conventions/blob/v1.41.0/docs/registry/attributes/gen-ai.md
  - Releases: https://github.com/open-telemetry/semantic-conventions/releases
- semantic-conventions-genai v0.1.0 (2026-11-21):
  - https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/docs/gen-ai/client-inference.md
  - https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/docs/gen-ai/execute-tool.md
  - https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/docs/gen-ai/gen-ai-agent-spans.md
  - https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/docs/gen-ai/client-invoke-agent.md
  - https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/docs/gen-ai/gen-ai-metrics.md
  - https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/docs/gen-ai/gen-ai-token-metrics.md
  - https://github.com/open-telemetry/semantic-conventions-genai/blob/v0.1.0/model/gen-ai/gen-ai-output-messages.json
  - Releases: https://github.com/open-telemetry/semantic-conventions-genai/releases
- Packages, read from the published wheel or tarball:
  - https://pypi.org/project/pydantic-ai-slim/2.79.0/
  - https://www.npmjs.com/package/@ai-sdk/otel/v/1.0.194
  - https://pypi.org/project/opentelemetry-instrumentation-genai-langchain/1.3b0/
  - https://pypi.org/project/opentelemetry-util-genai/1.3b0/
  - https://pypi.org/project/anthropic/2.21.0/
  - https://pypi.org/project/google-genai/3.8.0/
  - https://pypi.org/project/opentelemetry-instrumentation-google-genai/1.3b0/
  - https://pypi.org/project/opentelemetry-instrumentation-openai-v2/2.4b0/
  - https://pypi.org/project/opentelemetry-instrumentation-botocore/0.67b1/
- API references:
  - https://developers.openai.com/api/reference/resources/chat
  - https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls
  - https://platform.claude.com/docs/en/build-with-claude/streaming
  - https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html
  - https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ToolUseBlock.html
  - https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ToolResultBlock.html
  - https://ai.google.dev/api/generate-content
