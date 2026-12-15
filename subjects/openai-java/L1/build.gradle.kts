// L0 (and L1, the same build) of openai-java (ADR-0032, 2026-12-14 amendment): the official OpenAI
// Java SDK in a plain Java application, with the OpenTelemetry SDK's autoconfigure module and OTLP
// exporters as the application's pipeline.
// Versions are exact: the BOMs pin everything they manage, gradle.lockfile records the
// resolution, and gradle/verification-metadata.xml the SHA-256 of every artifact. Refresh both with
// `uv run python -m tools.refresh_locks --subject openai-java`.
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
    implementation("com.openai:openai-java:5.2.0")
    implementation("io.opentelemetry:opentelemetry-sdk-extension-autoconfigure")
    implementation("io.opentelemetry:opentelemetry-exporter-otlp")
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
