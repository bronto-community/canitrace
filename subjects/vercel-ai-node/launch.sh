#!/bin/sh
# Starts the vercel-ai-node driver for the layer baked into the image (ADR-0013, ADR-0026,
# ADR-0028).
#
# The driver is an ES module. OpenTelemetry JS patches ES modules only through its loader hook,
# which its ESM documentation (opentelemetry-js doc/esm-support.md) starts with
# --experimental-loader=@opentelemetry/instrumentation/hook.mjs: L3-auto runs with it and the
# zero-code bundle as that document starts it for an ES module application (`--import
# @opentelemetry/auto-instrumentations-node/register`, ADR-0019), as for anthropic-node. L0 and
# L2 install no instrumentation that patches modules (L2's integration is registered with the
# AI SDK by the driver) and run the driver plainly. Bare specifiers given to these flags resolve
# from the working directory, the installed project.
set -eu
cd /opt/subject
HOOK=--experimental-loader=@opentelemetry/instrumentation/hook.mjs
BUNDLE=--import=@opentelemetry/auto-instrumentations-node/register
case "${CANITRACE_LAYER}" in
    L3-auto) exec node "${HOOK}" "${BUNDLE}" driver.mjs ;;
    *) exec node driver.mjs ;;
esac
