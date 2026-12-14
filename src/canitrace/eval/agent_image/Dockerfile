# The eval's agent image (ADR-0030, phase A): a runtime's toolchain, the coding agent's
# command-line tool at a pinned version, git and curl (libatomic1 is what node needs besides). TOOLCHAIN_IMAGE is the pinned image the
# runtime builds with (python, node, or gradle for java) and NODE_IMAGE the pinned Node.js image,
# whose node and npm install the agent; both come from src/canitrace/runner/images.Dockerfile.
# The container runs as an unprivileged user with a read-only root file system; only the
# workspace, its home directory and /tmp are writable (runner.policy, role agent).
ARG NODE_IMAGE
ARG TOOLCHAIN_IMAGE
FROM ${NODE_IMAGE} AS node
FROM ${TOOLCHAIN_IMAGE} AS agent
ARG AGENT_PACKAGE
ARG AGENT_VERSION
ARG UV_VERSION
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git libatomic1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install --global --no-fund --no-audit "${AGENT_PACKAGE}@${AGENT_VERSION}" \
    && npm cache clean --force
# Python's toolchain also gets uv, which the test repositories' locks were compiled with.
RUN if command -v pip >/dev/null 2>&1; then \
        pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
            "uv==${UV_VERSION}"; \
    fi
COPY run-agent app-env /usr/local/bin/
RUN chmod 0755 /usr/local/bin/run-agent /usr/local/bin/app-env
ENTRYPOINT ["/usr/local/bin/run-agent"]

# The stub agent, for the eval's plumbing tests only: built with `--target=stub` and the build
# context `stub-source=src/canitrace/eval/stub`, so the real agent's image (the last stage) never
# contains it.
FROM agent AS stub
RUN if ! command -v python3 >/dev/null 2>&1; then \
        apt-get update \
        && apt-get install -y --no-install-recommends python3 \
        && rm -rf /var/lib/apt/lists/*; \
    fi
COPY --from=stub-source stub_agent.py /opt/eval-stub/stub_agent.py

FROM agent
