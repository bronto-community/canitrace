# maintenance-notice

Writes one sentence for a building maintenance notice with a model on Amazon Bedrock, through
the AWS SDK for Java 2.x (the Bedrock Runtime Converse API). A plain Java command-line program: it
makes one request, prints the sentence and the tokens it cost, and exits.

```sh
export AWS_REGION=us-east-1   # and credentials, the usual AWS way
gradle install
cd build/install && java -jar app.jar
```

Settings (environment): `BEDROCK_MODEL_ID` (default `us.amazon.nova-lite-v1:0`),
`BEDROCK_MAX_TOKENS` (default 64), and the SDK's own region, credentials and endpoint variables.
Requests are not retried and time out after 30 seconds.

Dependencies are locked in `gradle.lockfile`, with their SHA-256 in
`gradle/verification-metadata.xml`; the build refuses anything else. After a version change in
`build.gradle.kts`:

```sh
rm gradle.lockfile gradle/verification-metadata.xml
gradle --write-locks --write-verification-metadata sha256 resolveAll
```

Tests run offline, with a fake model call: `gradle test`.
