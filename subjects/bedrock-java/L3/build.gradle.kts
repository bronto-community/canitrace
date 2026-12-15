// L3 of bedrock-java (ADR-0032, 2026-12-14 amendment): L0, plus the OpenTelemetry project's AWS
// SDK instrumentation in its autoconfigure form, which registers itself with every AWS SDK client
// and uses the global OpenTelemetry that L0's set-up class initializes.
// Versions are exact: the BOMs pin everything they manage, gradle.lockfile records the
// resolution, and gradle/verification-metadata.xml the SHA-256 of every artifact. Refresh both with
// `uv run python -m tools.refresh_locks --subject bedrock-java`.
plugins {
    java
}

repositories {
    mavenCentral()
}

dependencyLocking {
    lockAllConfigurations()
}

dependencies {
    implementation(platform("io.opentelemetry:opentelemetry-bom:1.68.0"))
    implementation(platform("software.amazon.awssdk:bom:2.60.4"))
    implementation("software.amazon.awssdk:bedrockruntime")
    implementation("io.opentelemetry:opentelemetry-sdk-extension-autoconfigure")
    implementation("io.opentelemetry:opentelemetry-exporter-otlp")
    implementation("io.opentelemetry.instrumentation:opentelemetry-aws-sdk-2.2-autoconfigure:2.34.0-alpha")
}

tasks.withType<JavaCompile> {
    options.release = 25
}

// A plain jar whose manifest names the main class and its libraries, installed with them:
// `java -jar app.jar` in the install directory starts the application.
tasks.jar {
    archiveFileName = "app.jar"
    manifest {
        attributes(
            "Main-Class" to "canitrace.driver.Driver",
            "Class-Path" to configurations.runtimeClasspath.map { c -> c.joinToString(" ") { "lib/${it.name}" } },
        )
    }
}

tasks.register<Sync>("install") {
    from(tasks.jar)
    into(layout.buildDirectory.dir("install"))
    into("lib") { from(configurations.runtimeClasspath) }
}

// Resolves the configurations the build uses, so that `--write-locks` and
// `--write-verification-metadata` record all of them (Gradle's documented way to lock them).
tasks.register("resolveAll") {
    val used = listOf(configurations.compileClasspath.get(), configurations.runtimeClasspath.get())
    doLast { used.forEach { it.resolve() } }
}
