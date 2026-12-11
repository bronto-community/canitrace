# A subject image for spring-ai-java (ADR-0013, ADR-0029, ADR-0032). Two stages: the pinned
# Gradle image builds the application from one layer's Gradle build, every dependency at the
# version gradle.lockfile records and checked against gradle/verification-metadata.xml (SHA-256),
# then the pinned Java runtime image gets the application jar, its libraries and the layer's
# bootstrap file, if it has one. GRADLE_IMAGE and JAVA_IMAGE are the pinned references from
# src/canitrace/runner/images.Dockerfile and LAYER the layer id; canitrace.measure passes them,
# subjects/_shared/java as the build context "shared" and the layer's bootstrap file (or nothing)
# as the build context "setup". The image has no entrypoint of its own: the runner starts it with
# the layer's declared start command, in this working directory, where Spring Boot reads
# application.properties and `-javaagent:opentelemetry-javaagent.jar` finds the agent.
ARG GRADLE_IMAGE
ARG JAVA_IMAGE
FROM ${GRADLE_IMAGE} AS build
ARG LAYER
WORKDIR /build
COPY ${LAYER}/ /build/
COPY --from=shared CanitraceDriver.java /build/src/main/java/canitrace/driver/
COPY Driver.java /build/src/main/java/canitrace/driver/
RUN GRADLE_USER_HOME=/tmp/gradle-home gradle --no-daemon --quiet --dependency-verification=strict install \
    && rm -rf /tmp/gradle-home

FROM ${JAVA_IMAGE}
ARG LAYER
WORKDIR /opt/subject
COPY --from=build /build/build/install/ /opt/subject/
COPY --from=setup . /opt/subject/
ENV CANITRACE_LAYER=${LAYER}
