# A subject image for openai-agents-node (ADR-0013, ADR-0026, ADR-0029): the pinned Node.js image, one
# layer's npm lock installed with `npm ci` (every package checked against its integrity hash, no
# lifecycle scripts), the driver, the shared driver module and the layer's bootstrap file, if it
# has one. NODE_IMAGE is the pinned reference from src/canitrace/runner/images.Dockerfile and
# LAYER the layer id; canitrace.measure passes both, subjects/_shared/node as the build context
# "shared" and the layer's bootstrap file (or nothing) as the build context "setup". The image
# has no entrypoint of its own: the runner starts it with the layer's declared start command, in
# this working directory, where `--import ./telemetry.mjs` finds the bootstrap.
ARG NODE_IMAGE
FROM ${NODE_IMAGE}
ARG LAYER
WORKDIR /opt/subject
COPY ${LAYER}/package.json ${LAYER}/package-lock.json /opt/subject/
RUN npm ci --ignore-scripts --omit=dev --no-audit --no-fund --no-update-notifier \
        --cache=/tmp/npm-cache \
    && rm -rf /tmp/npm-cache
# The shared module sits next to the driver, which imports it as ./canitrace-driver.mjs.
COPY --from=shared canitrace-driver.mjs /opt/subject/
COPY --from=setup . /opt/subject/
COPY driver.mjs /opt/subject/
ENV CANITRACE_LAYER=${LAYER}
