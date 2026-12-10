#!/bin/sh
# Starts the anthropic-node driver for the layer baked into the image (ADR-0013, ADR-0026).
#
# The driver is an ES module. OpenTelemetry JS patches ES modules only through its loader hook,
# which its ESM documentation (opentelemetry-js doc/esm-support.md) starts with
# --experimental-loader=@opentelemetry/instrumentation/hook.mjs: L3 runs with it, as its
# instrumentation needs, and so does L3-auto, the zero-code bundle as that document starts it
# for an ES module application (`--import @opentelemetry/auto-instrumentations-node/register`,
# ADR-0019). L0 and L1 install no instrumentation and run the driver plainly. Bare specifiers
# given to these flags resolve from the working directory, the installed project.
set -eu
cd /opt/subject
HOOK=--experimental-loader=@opentelemetry/instrumentation/hook.mjs
BUNDLE=--import=@opentelemetry/auto-instrumentations-node/register
case "${CANITRACE_LAYER}" in
    L3) exec node "${HOOK}" driver.mjs ;;
    L3-auto) exec node "${HOOK}" "${BUNDLE}" driver.mjs ;;
    *) exec node driver.mjs ;;
esac
