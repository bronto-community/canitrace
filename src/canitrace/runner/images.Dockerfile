# The pinned images (ADR-0012, ADR-0017). Never built: each FROM line is one pin,
# `FROM name:tag@sha256:<multi-arch index digest> AS <key>`, read by
# canitrace.runner.plan.pinned_images(). It is a Dockerfile so that Dependabot's docker ecosystem
# proposes new tags and digests for it (.github/dependabot.yml).
FROM otel/opentelemetry-collector-contrib:0.166.0@sha256:3e18fe04181de50bdd72e23ad4a4d6214b54351e63d496f1c58127cc4541ad7f AS collector
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS python
