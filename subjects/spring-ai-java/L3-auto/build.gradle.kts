// L3-auto of spring-ai-java (ADR-0032): L0, plus the OpenTelemetry Java agent, installed next to
// the application as opentelemetry-javaagent.jar. Versions are exact: the two BOMs
// pin everything they manage, gradle.lockfile records the resolution, and
// gradle/verification-metadata.xml the SHA-256 of every artifact. Refresh both with
// `uv run python -m tools.refresh_locks --subject spring-ai-java`.
plugins {
    java
}

repositories {
    mavenCentral()
}

dependencyLocking {
    lockAllConfigurations()
}

val agent: Configuration = configurations.create("agent")

dependencies {
    agent("io.opentelemetry.javaagent:opentelemetry-javaagent:2.34.0")
    implementation(platform("org.springframework.boot:spring-boot-dependencies:4.2.0"))
    implementation(platform("org.springframework.ai:spring-ai-bom:2.1.0"))
    implementation("org.springframework.ai:spring-ai-starter-model-openai")
    implementation("org.springframework.boot:spring-boot-starter-opentelemetry")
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
    from(agent) { rename { "opentelemetry-javaagent.jar" } }
}

// Resolves the configurations the build uses, so that `--write-locks` and
// `--write-verification-metadata` record all of them (Gradle's documented way to lock them).
tasks.register("resolveAll") {
    val used = listOf(configurations.compileClasspath.get(), configurations.runtimeClasspath.get(), agent)
    doLast { used.forEach { it.resolve() } }
}
