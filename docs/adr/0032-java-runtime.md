# ADR-0032: Java as a subject runtime, and spring-ai-java

- Status: accepted
- Date: 2026-12-11
- Amends: ADR-0012 (Images), ADR-0013 (The catalogue, Locks), ADR-0017 (image pins),
  ADR-0021 (OBI's configuration, the gate), ADR-0026 (runtimes), ADR-0029 (how a bootstrap is
  loaded)

## Context

Much GenAI code on servers runs on the JVM, most of it in Spring Boot applications, and the JVM
has its own answer to "what do I get, natively and with each instrumentation?": libraries
observe themselves through Micrometer, and the OpenTelemetry Java agent instruments the process
from a `-javaagent`. ADR-0026 made runtimes data and said a third would need its own lock format
and OBI gate. ADR-0031 expected the JVM to bring the Java agent next to a library's own
Micrometer spans. The first Java subject is Spring AI, calling the OpenAI Chat Completions mock
(ADR-0011) with openai-python's calls.

Facts, checked on 2026-12-11 against Maven Central, the release tags, the published sources and
by running them (sources in `subjects/spring-ai-java/subject.toml`):

- **Java.** 25 is the current LTS. `eclipse-temurin:25.0.5.1_2-jre-noble` (Ubuntu noble, a POSIX
  shell and coreutils, no Python or Node.js) has a multi-arch index digest. HotSpot's diagnostic
  option `PauseAtStartup` makes the JVM create a file early in its start-up and wait until the
  file is removed; it runs before the JVM installs its signal handlers (`Threads::create_vm`).
- **Spring AI** 2.1.0 (2026-11-20) is built on Spring Boot 4.2.0 (2026-11-19). Its OpenAI chat
  model uses the official `com.openai:openai-java-core` 4.101.0 on OkHttp, a client Spring AI
  builds itself; it reads `OPENAI_BASE_URL` and `OPENAI_API_KEY` like the other OpenAI SDKs. Its
  telemetry is Micrometer observations: `gen_ai.client.operation` for each chat model call (a
  span `chat <model>` and a timer, `gen_ai.system`, token counts, finish reasons),
  `gen_ai.client.token.usage`, `spring.ai.chat.client` and one span per advisor for the
  ChatClient, and Micrometer's OkHttp observation for each HTTP request, which also propagates
  trace context. Six options log content, all off by default; prompts and completions go to the
  application's log.
- **Spring Boot's pipeline.** `spring-boot-starter-opentelemetry` 4.2.0 brings
  `micrometer-tracing-bridge-otel` 1.8.0, `micrometer-registry-otlp` 1.18.0 and the OpenTelemetry
  SDK 1.68.0. Spring Boot maps `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_SERVICE_NAME` onto its
  settings and samples 10% of traces unless `management.tracing.sampling.probability` says
  otherwise. It has no OTLP log export of its own: that needs the OpenTelemetry project's Logback
  appender, installed in code.
- **The OpenTelemetry Java agent** 2.34.0 (2026-11-18). Its release has no Spring AI module (one
  was merged to main on 2026-10-16, in no release); its `openai-java` module declares
  `[1.1.0,3)`; Micrometer bridging is off by default. There is no library instrumentation of
  Spring AI, and the `openai-java` library instrumentation wraps a client the application
  builds, which Spring AI does not let it do. Spring publishes no OpenTelemetry package of its own.
- **Build and lock.** Maven has no lock file; Maven 4 is a release candidate. Gradle 9.9.4
  (`gradle:9.9.4-jdk25-noble`) has dependency locking (`gradle.lockfile`, versions) and dependency
  verification (`gradle/verification-metadata.xml`, SHA-256 per artifact, enforced by the build).
- **OBI** v1.0.0 instruments any process's plain HTTP from the socket, the JVM's too. By default
  it also injects a Java agent of its own into every JVM through dynamic attach (for TLS inside
  the JVM, virtual-thread context and JVM runtime metrics); it waits up to two seconds for the
  JVM's SIGQUIT handler and otherwise refuses, without retrying.

## Decision

### The runtime

| runtime | image key | ecosystem | lock format | build arguments |
| --- | --- | --- | --- | --- |
| `java` | `java` | `maven` | `gradle-lockfile` | `JAVA_IMAGE`, `GRADLE_IMAGE` |

`Runtime` gains `build_images`: further pinned images a runtime's Dockerfile builds with, passed
as their own build arguments and counted in the image's content tag. Java's is the pinned Gradle
image; the application then runs on the pinned Temurin JRE. Both pins are in
`runner/images.Dockerfile`; Dependabot proposes Temurin's patch updates only, as for Node.js and
Python. A package is `group:artifact` in the `maven` ecosystem. The run manifest's runtime
version is the tag's (`25.0.5.1_2`).

### Gradle locks

Each layer of a Java subject is a Gradle build: `<layer>/build.gradle.kts` (the `java` plugin
only, no plugin to lock), `settings.gradle.kts`, `gradle.lockfile` (the layer's declared `lock`)
and `gradle/verification-metadata.xml`. The build declares Spring Boot's and Spring AI's BOMs,
which pin every version they manage, and installs the application as a plain jar whose manifest
names its libraries, so `java -jar app.jar` starts it. The image build runs Gradle with strict
dependency verification: every artifact is checked against its SHA-256 and nothing the lock does
not name is resolved. The network is used during the build only, as for pip and npm.

The loader requires, next to each lock, the build file and the verification metadata, and a
SHA-256 for every locked module. Versions are read by `group:artifact`; a module locked at two
versions (OkHttp 4 on the compile classpath, 5 at run time) is read at its runtime version.
`tools/refresh_locks.py` writes every layer's lock and metadata afresh with Gradle's documented
`--write-locks --write-verification-metadata sha256` over a task that resolves the build's
configurations, L0 first, in the pinned Gradle image, each layer with an empty Gradle home: with
a warm cache Gradle leaves parent POMs out of the metadata, and the image build, which starts
cold, then refuses them. The BOMs keep L0's versions in every layer; the catalogue's check after
a refresh says if one moved. Refreshing twice wrote identical files.

Maven was not taken: without a lock, reproducibility would rest on the BOMs alone, with no
hash check of what is downloaded.

### Start and bootstrap

`start` runs the jar: `java -jar {entrypoint}`, `{entrypoint}` being `/opt/subject/app.jar`;
the Java agent is a `-javaagent:opentelemetry-javaagent.jar` option, the jar installed next to the
application from the layer's lock. No harness flags. A third way of loading a bootstrap joins
ADR-0029's two: Spring Boot reads `application.properties` from the working directory, so a Java
bootstrap must have that name and `start` names no file. spring-ai-java's
`application.properties` sets the sampling probability to 1.0, nothing else: the endpoint and the
service name come from the standard variables, which Spring Boot maps.

### The driver

`subjects/_shared/java/CanitraceDriver.java` is the shared driver: it starts the Spring Boot
application without a web server, checks the layer, runs the scenario and closes the
application, which flushes Spring Boot's exporters, with the exit codes 0 to 3. Export failures
are what the SDK's exporters log (java.util.logging) and what Micrometer's OTLP registry logs.
The Java agent's exporters log inside the agent, to stderr, which the driver cannot count; a
failed export there shows as missing telemetry. The application sets what the other drivers set
in code: no retries (`spring.ai.openai.max-retries=0`, so a 429 stays one request) and a 30
second timeout. It calls `ChatClient` from Spring AI's auto-configured builder, as Spring AI's
documentation does.

### Layers of spring-ai-java

- **L0**: Spring AI's observations, exported by Spring Boot's starter with the bootstrap above.
  The driver checks the OpenTelemetry SDK bean samples every trace and metrics go to Micrometer's
  OTLP registry.
- **L1**: L0 with all six content options on, as environment variables Spring Boot binds. The
  driver checks each is bound. The content goes to the console only.
- **No L2, no L3** (above).
- **L3-auto**: L0 plus the Java agent, as an application that adds the agent: Spring Boot's
  pipeline is part of the application's dependencies and stays, with L0's bootstrap. This is the
  combination ADR-0031 expected, measured as a layer because the agent is how users add it.
  `OTEL_SERVICE_NAME` only. The driver checks the agent is attached and L0's pipeline is there.
- **OBI**: L0 with OBI next to it.

### OBI for Java

OBI instruments `*java*`. A JVM can neither fork nor exec, and the image has only a POSIX shell,
so the Java gate (`obi.JAVA_GATE`, run as `sh -c`) starts the image's command at once with
`-XX:+UnlockDiagnosticVMOptions -XX:+PauseAtStartup -XX:PauseAtStartupFile=<tmp file>`: the
paused JVM is the waiting process OBI's one poll finds (its command line lacks the gate mark),
and on the go signal the gate removes the file and the same process goes on. The gate keeps the
protocol: exit code to the FIFO, exit on the release signal. A POSIX shell waits for a signal
only by waiting for a child, so it polls with short sleeps, which run no java.

The paused JVM has no SIGQUIT handler yet, so OBI's Java agent injection would be refused after
its two-second wait, or, when the go comes sooner, race the start. It is turned off
(`javaagent.enabled: false`) for Java subjects and listed with the harness keys, so a recipe's
deployment configuration keeps OBI's default. What the injected agent serves (TLS inside the
JVM, virtual-thread context, JVM runtime metrics) is not used by a plain HTTP call to the mock;
against the real API, over TLS, OBI v1.0.0 would need it to see the call, and the results say so.

### CI

No workflow change: `subject_ids()` lists spring-ai-java, so the matrix gets a
`sandbox (spring-ai-java)` job running `tests/sandbox/test_measure_spring_ai_java.py` and the OBI
tests. The order of the spans in Spring Boot's batch export varies from run to run, so the docker
tests compare spring-ai-java's spans between repeats as a set, without times, ids and addresses,
instead of field by field in export order.

## Results of a trial on 2026-12-11

Docker Desktop, the docker tests' two repeats per scenario (golden
`tests/fixtures/golden/measure/spring-ai-java.json`) and a one-repeat trial of every layer and
scenario with the same outcomes; capability and conformance passes out of the scored checks,
summed over the three scenarios:

- L0 and L1: 27 of 36 and 14 of 33. Spring AI's chat span `chat <model>` has the operation,
  both models, the response id, token counts with cache reads and an error status, under
  `gen_ai.system`. It is an INTERNAL span, not CLIENT; its finish reasons are one string
  (`["STOP"]`, upper case) and its token counts strings, as Micrometer's key values are; the
  duration is a timer named `gen_ai.client.operation` in milliseconds, so
  `gen_ai.client.operation.duration` is missing, and token usage is a counter, not a histogram;
  chat.error has no `error.type`. Every span comes through Spring Boot's bridge (scope
  `org.springframework.boot`): the ChatClient's, two advisors', the chat call and Micrometer's
  OkHttp request span (no HTTP semantic-convention attributes), which injects `traceparent`.
  L1's content goes to the console only, so L1 scores as L0.
- L3-auto: 27 of 36 and 14 of 33, the same checks from the same span, except that chat.error's
  `error.type` now fails instead of missing: the agent's OkHttp span carries `error.type` 429,
  and it is not the call span. The agent adds no GenAI telemetry (no Spring AI module; its
  `openai-java` module adds nothing for 4.101.0). It adds its own OkHttp CLIENT span for the
  request, `http.client.request.duration`, JVM metrics, a span for Micrometer's own OTLP metrics
  export, and the application's log lines over OTLP (its Logback instrumentation). With the agent
  attached, **every span Spring Boot exports is a root**: the chat span loses its ChatClient
  parent and the OkHttp observation its chat parent, and the agent's OkHttp span is a root of
  another trace, so the one request has two HTTP CLIENT spans in unrelated traces, and two HTTP
  duration metrics (Micrometer's `okhttp.requests`, the agent's `http.client.request.duration`).
  Whether the request then carries two `traceparent` headers the journal cannot show (ADR-0031).
- OBI: 31 of 36 and 31 of 33. OBI's CLIENT span `chat <model>` passes every call, usage and
  error check, and its metrics are the conventions' histograms. Spring AI's own chat span is a
  second call span (`span.single` fails: 2 spans for 1 call), and Spring AI's token counter
  shares its name with OBI's histogram, so input tokens sum to 46 for a call of 23
  (`metric.token_usage` fails): OBI next to an application that observes itself duplicates the
  call span and the token metric.

OBI's own Java agent injection is turned off in the harness, because the gate pauses the JVM at startup. The mocks speak plain HTTP, so eBPF sees the calls without it. Users who run OBI with its defaults get the injection on, which this measurement does not cover.

## Consequences

- A third runtime needed a lock format, a build image, a gate and a third way to load a
  bootstrap; the next Java subject needs only data and a driver.
- Java images build with Gradle in Docker, and Java locks are refreshed with Docker.
- Spring AI's OpenAI chat model compares call for call with openai-python and openai-node.
- OBI on Java is measured without its Java agent; the TLS case is not measured, as for every
  runtime (the mocks are plain HTTP).
- When the Java agent releases its Spring AI module, or widens `openai-java`, L3-auto is measured
  again and will duplicate Spring AI's own call span.
- L1's content is not in the evidence until the pipeline exports logs; adding the OpenTelemetry
  Logback appender to the bootstrap would need a bootstrap of more than one file.

## Amendment, 2026-12-14: openai-java and bedrock-java, and a plain-Java pipeline

Two provider SDKs join spring-ai-java on the Java runtime, each with the same calls as its
Python subject: `openai-java`, the official OpenAI Java SDK `com.openai:openai-java` 5.2.0
(2026-12-12), against the Chat Completions mock, and `bedrock-java`, the AWS SDK for Java 2.x
`software.amazon.awssdk:bedrockruntime` 2.60.4 (2026-12-10), against the Converse mock
(ADR-0022). Research dated 2026-12-14, a source per layer in each `subject.toml`.

### A plain SDK runs in a plain Java application

Users of a provider SDK do not necessarily run Spring, and Spring Boot's pipeline changes what a
library instrumentation can export (below). So the two SDK subjects run in a plain Java
application whose pipeline is the OpenTelemetry Java SDK with its autoconfigure module and OTLP
exporters, the counterpart of the Python and Node.js pipelines:
`io.opentelemetry:opentelemetry-sdk-extension-autoconfigure` and `opentelemetry-exporter-otlp`,
versions from `io.opentelemetry:opentelemetry-bom` 1.68.0. Spring Boot stays the pipeline of
spring-ai-java, a Spring framework.

The SDK is 1.68.0 (2026-11-06), not the newest 1.69.0 (2026-12-11). The newest instrumentation
release, opentelemetry-java-instrumentation 2.34.0, is built against 1.68 and its BOM imports
`opentelemetry-bom` 1.68.0; with SDK 1.69.0 its AWS SDK instrumentation fails as soon as a
client is built (`AbstractMethodError` on `ConfigProvider.getInstrumentationConfig()`: 1.69.0
moved `DeclarativeConfigProperties` from the incubator into the stable API, and the incubator
2.34.0 brings is 1.68's). A layer may not change L0's pins, so every layer uses the version the
instrumentation is built for, which is also the version Spring Boot 4.2.0 pins for
spring-ai-java. The pipeline moves to 1.69 with the first instrumentation release built
against it.

- **A runtime has named pipelines.** `catalogue.Runtime.pipelines` maps a name to a `Pipeline`
  (its packages, and what sets it up when a layer has no set-up file); the first is the default.
  Java has `spring-boot` (the default, Spring Boot's OpenTelemetry starter) and `sdk` (the two
  packages above). A subject picks one with the optional `runtime.pipeline` in `subject.toml`;
  both SDK subjects say `sdk`. The recipe's pipeline packages are the subject's pipeline's
  (`catalogue.pipeline`), and its "no set-up file" sentence names the pipeline's set-up (Spring
  Boot's starter) or the Java agent.
- **A set-up class as the bootstrap.** The SDK's documented set-up is code:
  `AutoConfiguredOpenTelemetrySdk.initialize()`, which reads the OTEL_* variables and sets
  `GlobalOpenTelemetry`. Its OTLP exporters default to gRPC, where the Python and Node.js
  set-ups and the Java agent use OTLP/HTTP protobuf, so the shared set-up class
  `subjects/_shared/java/Telemetry.java` (package `telemetry`) builds the same SDK with
  `AutoConfiguredOpenTelemetrySdk.builder()`, a default of `otel.exporter.otlp.protocol` =
  `http/protobuf` (`addPropertiesSupplier`, which the environment overrides) and
  `setResultAsGlobal()`, in its static initializer. It is a third form of Java bootstrap next to `application.properties`: a
  `*.java` file of any name, compiled into the application with the driver (the Dockerfiles copy
  the `setup` context into `src/main/java/telemetry/`). `start` names no file;
  `runner.launcher` accepts it (`compiled_suffix`) and passes its class name in
  `CANITRACE_BOOTSTRAP`, as for a Python module, and the driver loads it before anything else
  runs, as an application initializes its telemetry first. The recipe places it with the
  application's sources, loaded first in `main`.
- **A second shared driver.** `subjects/_shared/java/CanitraceSdkDriver.java` is the plain
  counterpart of `CanitraceDriver.java`: it loads the set-up class, checks that the global
  tracer, meter and logger providers are the SDK's, sample every trace and export over OTLP,
  runs the scenario, then flushes and shuts the providers down, counting a flush that does not
  complete and any exporter warning (java.util.logging) as a failed export. Exit codes as
  ADR-0013.
- **L3-auto has no set-up class.** The Java agent sets the SDK up itself, as the zero-code
  bundles do for Python and Node.js; its layer is L0's application with the agent and no
  bootstrap. L0, L1, L3 and OBI have the set-up class.

The earlier draft of this amendment hosted both subjects in Spring Boot, with Spring
configuration classes as code bootstraps. It is replaced by the above: under Spring Boot 4.2 the
starter's OpenTelemetry SDK has no metric exporter (metrics go through Micrometer's OTLP registry
only), so metrics a library instrumentation records through the OpenTelemetry API were dropped,
and bedrock-java's L3 lost `gen_ai.client.token.usage` and `gen_ai.client.operation.duration`.
That is a property of the Spring host, not of the SDK; spring-ai-java, whose instrumentation is
Micrometer's, is not affected.

### Layers

- **openai-java**: L0; L1 (`OPENAI_LOG=debug`, the SDK's only telemetry option, to stderr); no
  L2; **no L3**; L3-auto, the Java agent 2.34.0; OBI.
- **bedrock-java**: L0 only of the SDK's own (its metric publishers go to CloudWatch or EMF logs,
  added in code; no environment switch), no L2 (ADOT Java 2.33.0 is a distribution of the agent
  2.33.1 and adds nothing for Converse); L3,
  `io.opentelemetry.instrumentation:opentelemetry-aws-sdk-2.2-autoconfigure` 2.34.0-alpha, which
  the AWS SDK loads as a global execution interceptor and which reports through the
  `GlobalOpenTelemetry` L0's set-up class sets, so the layer adds the package and nothing else;
  L3-auto, the Java agent 2.34.0, whose aws-sdk-2.2 module is L3's; OBI.

The AWS SDK for Java reads `AWS_REGION`, `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` and the credentials
from the environment, which the Bedrock wiring already sets (ADR-0026's 2026-12-10 amendment).
Its default HTTP client speaks HTTP/1.1 to the mock.

### openai-java's community instrumentation breaks the current SDK

The library instrumentation `io.opentelemetry.instrumentation:opentelemetry-openai-java-1.1`
2.34.0-alpha (2026-11-18, the newest release of opentelemetry-java-instrumentation) wraps a client
the application builds (`OpenAITelemetry.builder(openTelemetry).build().wrap(client)`) and checks
no version. The agent's copy of the module declares `[1.1.0,3)`; `[1.1.0,)` exists only on main,
unreleased. Wrapped around an openai-java 5.2.0 client as its README shows, every chat call fails
before its request is sent with `java.lang.NoSuchMethodError: 'com.openai.models.ChatModel
com.openai.models.chat.completions.ChatCompletionCreateParams.model()'`
(`ChatAttributesGetter.getRequestModel`; 5.0.0 made the generated getters return `Optional`). It
does not decline, as the Node.js and Python instrumentations do: a user who follows the README
today gets a failing application.

That is what users get, but the harness cannot record it yet: `measure` refuses a run that
exits non-zero or makes fewer requests than scripted as unfit to score, the result has no field
saying the instrumentation broke the application, and the recipe has no caveat for it (ADR-0027
defers `instrumentation-declined` for the same reason). Recording such a layer, scored 0 with the
failure in its evidence and an `instrumentation-breaks-app` caveat, needs `measure`, the result
and recipe schemas and the site; it is left to a later ADR, together with rubric v2 and the
deferred `instrumentation-declined` caveat. Until then openai-java has no L3, and the breakage is
recorded in its `subject.toml`. Measuring against openai-java 4 instead would not measure the
current SDK.

### Results of a trial on 2026-12-14

One repeat of every layer and scenario on Docker Desktop, on the plain-Java pipeline; capability
and conformance passes out of the scored checks, summed over the three scenarios:

- openai-java: OBI 36 of 36 and 33 of 33 (its CLIENT span `chat <model>` is the only call span:
  the SDK traces nothing, so nothing duplicates); L0, L1 and L3-auto 0. L3-auto's agent leaves
  openai-java 5.2.0 alone (its module's muzzle range) and adds an OkHttp CLIENT span for the
  request, which carries `traceparent`. L1's debug log goes to stderr only.
- bedrock-java: L3 and L3-auto both 28 of 32 and 25 of 29, the same instrumentation with the
  same results, GenAI metrics included now that the pipeline exports OpenTelemetry metrics; L0
  and OBI 0 (OBI sees only HTTP for Converse, as for bedrock-python). Both miss `error.type` on
  chat.error and the cache-read token count on chat.cached, and count input tokens without the
  cached ones, as the instrumentation does on every runtime. Both propagate with
  `X-Amzn-Trace-Id` only, never `traceparent`. The agent adds no HTTP span for the SDK's Apache 5
  client.
- Duplicates (ADR-0031): none of a call span, HTTP span or propagation header in any layer, and
  no GenAI metric twice.
