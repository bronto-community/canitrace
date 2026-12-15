// Versions are exact: the two BOMs pin everything they manage, gradle.lockfile records the
// resolution and gradle/verification-metadata.xml the SHA-256 of every artifact, which the build
// checks. Refresh both after a version change:
//   gradle --write-locks --write-verification-metadata sha256 resolveAll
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
    implementation(platform("org.springframework.boot:spring-boot-dependencies:4.2.0"))
    implementation(platform("org.springframework.ai:spring-ai-bom:2.1.0"))
    implementation("org.springframework.ai:spring-ai-starter-model-openai")

    testImplementation("org.junit.jupiter:junit-jupiter")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
}

tasks.withType<JavaCompile> {
    options.release = 25
}

tasks.test {
    useJUnitPlatform()
}

// A plain jar whose manifest names the main class and its libraries, installed with them:
// `java -jar app.jar` in the install directory starts the application.
tasks.jar {
    archiveFileName = "app.jar"
    manifest {
        attributes(
            "Main-Class" to "garden.Application",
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
// `--write-verification-metadata` record all of them.
tasks.register("resolveAll") {
    val used = listOf(
        configurations.compileClasspath.get(),
        configurations.runtimeClasspath.get(),
        configurations.testCompileClasspath.get(),
        configurations.testRuntimeClasspath.get(),
    )
    doLast { used.forEach { it.resolve() } }
}
