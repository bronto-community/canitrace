// Versions are exact: the AWS SDK BOM pins every module it manages, gradle.lockfile records the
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
    implementation(platform("software.amazon.awssdk:bom:2.60.4"))
    implementation("software.amazon.awssdk:bedrockruntime")

    testImplementation(platform("org.junit:junit-bom:6.1.3"))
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
            "Main-Class" to "digest.Application",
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
