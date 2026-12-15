# Build stage: the tests run here, offline apart from the locked dependencies, which Gradle
# downloads and checks against gradle/verification-metadata.xml.
FROM gradle:9.9.4-jdk25-noble@sha256:665237f9c6302f39bd5a23fe9eae270e98481cebd368d9c845b92373125d512a AS build
WORKDIR /build
COPY . .
RUN GRADLE_USER_HOME=/tmp/gradle-home gradle --no-daemon --quiet --dependency-verification=strict build install \
    && rm -rf /tmp/gradle-home

FROM eclipse-temurin:25.0.5.1_2-jre-noble@sha256:22979b66470fe2b26bfe2716793388ddcc131cc6965772f1d0383c8154138fdd
WORKDIR /app
COPY --from=build /build/build/install/ /app/
CMD ["java", "-jar", "app.jar"]
