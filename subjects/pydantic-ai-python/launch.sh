#!/bin/sh
# Starts the pydantic-ai-python driver for the layer baked into the image (ADR-0013).
#
# L3-auto runs under opentelemetry-instrument, the zero-code bundle's launcher (ADR-0019). It works
# through a sitecustomize module on PYTHONPATH, which isolated mode (-I) would ignore, so L3-auto
# uses -P (no script directory on sys.path) instead. The other layers set up their telemetry in
# the driver and run it isolated.
set -eu
case "${CANITRACE_LAYER}" in
    L3-auto) exec opentelemetry-instrument python -P -B /opt/subject/driver.py ;;
    *) exec python -I -B /opt/subject/driver.py ;;
esac
