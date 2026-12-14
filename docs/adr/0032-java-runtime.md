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
