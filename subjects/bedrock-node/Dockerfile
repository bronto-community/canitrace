# A subject image for bedrock-node (ADR-0013, ADR-0022, ADR-0026): the pinned Node.js image, one
# layer's npm lock installed with `npm ci` (every package checked against its integrity hash, no
# lifecycle scripts), the driver, its launcher and the shared driver module. NODE_IMAGE is the
# pinned reference from src/canitrace/runner/images.Dockerfile and LAYER the layer id;
# canitrace.measure passes both, and subjects/_shared/node as the build context "shared".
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
COPY driver.mjs launch.sh /opt/subject/
ENV CANITRACE_LAYER=${LAYER}
ENTRYPOINT ["/bin/sh", "/opt/subject/launch.sh"]
