# newsletter-namer

Suggests a short, friendly name for the newsletter of a community garden, with the OpenAI API
through Spring AI. A Spring Boot command-line program: it makes one request, prints the name and
the tokens it cost, and exits.

```sh
export OPENAI_API_KEY=...
gradle install
cd build/install && java -jar app.jar
```

Settings (environment): `OPENAI_MODEL` (default `gpt-5-mini`, mapped in
`src/main/resources/application.properties`), and the client's own `OPENAI_API_KEY` and
`OPENAI_BASE_URL`. Requests are not retried and time out after 30 seconds.

Dependencies are locked in `gradle.lockfile`, with their SHA-256 in
`gradle/verification-metadata.xml`; the build refuses anything else. After a version change in
`build.gradle.kts`:

```sh
rm gradle.lockfile gradle/verification-metadata.xml
gradle --write-locks --write-verification-metadata sha256 resolveAll
```

Tests run offline, with a fake chat model: `gradle test`.
