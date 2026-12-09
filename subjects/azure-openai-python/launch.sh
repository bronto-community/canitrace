#!/bin/sh
# Starts the azure-openai-python driver for the layer baked into the image (ADR-0013).
#
# L3 runs under opentelemetry-instrument, the instrumentation's documented zero-code launcher,
# and so does L3-auto, the zero-code bundle (ADR-0019). It works through a sitecustomize module
# on PYTHONPATH, which isolated mode (-I) would ignore, so both use -P (no script directory on
# sys.path) instead. The other layers run the driver isolated.
set -eu
case "${CANITRACE_LAYER}" in
    L3 | L3-auto) exec opentelemetry-instrument python -P -B /opt/subject/driver.py ;;
    *) exec python -I -B /opt/subject/driver.py ;;
esac
