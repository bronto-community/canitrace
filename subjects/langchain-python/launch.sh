#!/bin/sh
# Starts the langchain-python driver for the layer baked into the image (ADR-0013).
#
# L3 runs under opentelemetry-instrument, the instrumentation's documented zero-code launcher. It
# works through a sitecustomize module on PYTHONPATH, which isolated mode (-I) would ignore, so L3
# uses -P (no script directory on sys.path) instead. The other layers run the driver isolated.
set -eu
case "${CANITRACE_LAYER}" in
    L3) exec opentelemetry-instrument python -P -B /opt/subject/driver.py ;;
    *) exec python -I -B /opt/subject/driver.py ;;
esac
