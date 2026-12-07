# The mock's runtime: the pinned Python image plus canitrace's locked runtime dependencies,
# installed by hash. canitrace's own code is not copied in: the runner bind-mounts src/
# read-only (ADR-0012). The empty dist-info only gives importlib.metadata the harness version.
ARG PYTHON_IMAGE
FROM ${PYTHON_IMAGE}
ARG CANITRACE_VERSION
COPY requirements.txt /opt/canitrace/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        --no-deps --require-hashes --only-binary=:all: -r /opt/canitrace/requirements.txt \
    && site="$(python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')" \
    && mkdir "$site/canitrace-${CANITRACE_VERSION}.dist-info" \
    && printf 'Metadata-Version: 2.1\nName: canitrace\nVersion: %s\n' "${CANITRACE_VERSION}" \
        > "$site/canitrace-${CANITRACE_VERSION}.dist-info/METADATA"
