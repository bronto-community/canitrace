# The sandbox probe (ADR-0012). PYTHON_IMAGE is the pinned reference from
# src/canitrace/runner/images.Dockerfile; the tests pass it in.
ARG PYTHON_IMAGE
FROM ${PYTHON_IMAGE}
COPY probe.py /opt/probe/probe.py
ENTRYPOINT ["python", "-I", "-B", "/opt/probe/probe.py"]
