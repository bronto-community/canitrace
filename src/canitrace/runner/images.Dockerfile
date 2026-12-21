# The pinned images (ADR-0012, ADR-0017). Never built: each FROM line is one pin,
# `FROM name:tag@sha256:<multi-arch index digest> AS <key>`, read by
# canitrace.runner.plan.pinned_images(). It is a Dockerfile so that Dependabot's docker ecosystem
# proposes new tags and digests for it (.github/dependabot.yml).
FROM otel/opentelemetry-collector-contrib:0.167.0@sha256:f563e1c93442c64c14b6922c9ec92ef611b74af509987e17014e685d64f2b8d0 AS collector
# Gradle, which builds Java subjects' images from their locked builds (ADR-0032). Not a measured
# runtime: the built application runs on the Java image below.
FROM gradle:9.9.4-jdk25-noble@sha256:665237f9c6302f39bd5a23fe9eae270e98481cebd368d9c845b92373125d512a AS gradle
# Java, the runtime of Java subjects (ADR-0032): Eclipse Temurin 25 (LTS), the JRE on Ubuntu noble.
FROM eclipse-temurin:25.0.5.1_2-jre-noble@sha256:22979b66470fe2b26bfe2716793388ddcc131cc6965772f1d0383c8154138fdd AS java
# Node.js, the runtime of Node.js subjects (ADR-0026): the active LTS line, Debian trixie slim.
FROM node:26.14.0-trixie-slim@sha256:0266f6c9d930c7e62881a56f737231ea23fc02b0e96703da0784a09032f71389 AS node
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS python
# OpenTelemetry eBPF Instrumentation, the sidecar of layer OBI (ADR-0021). Unlike the images above it
# is a measured input: a new pin changes OBI's results, so its update also updates the OBI layer
# of every subject.toml and is measured again.
FROM otel/ebpf-instrument:v1.0.1@sha256:a400abf1dabc2edae346adcb607e8e7b0f4f9885158906e27faaa9f33543cafe AS obi
