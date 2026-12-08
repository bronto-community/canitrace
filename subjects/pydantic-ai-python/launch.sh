#!/bin/sh
# Starts the pydantic-ai-python driver for the layer baked into the image (ADR-0013). Every layer
# sets up its telemetry in the driver, so every layer runs it isolated (-I).
set -eu
exec python -I -B /opt/subject/driver.py
