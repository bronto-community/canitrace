# A subject image for openai-agents-python (ADR-0013, ADR-0029): the pinned Python image, one layer's locked
# requirements installed by hash, the driver, the shared driver module and the layer's bootstrap
# file, if it has one. PYTHON_IMAGE is the pinned reference from
# src/canitrace/runner/images.Dockerfile and LAYER the layer id; canitrace.measure passes both,
# subjects/_shared/python as the build context "shared" and the layer's bootstrap file (or
# nothing) as the build context "setup". The image has no entrypoint: the runner starts it with
# the layer's declared start command.
ARG PYTHON_IMAGE
FROM ${PYTHON_IMAGE}
ARG LAYER
WORKDIR /opt/subject
COPY ${LAYER}/requirements.txt /opt/subject/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        --no-deps --require-hashes --only-binary=:all: -r /opt/subject/requirements.txt
# /opt/subject goes on sys.path through a .pth file: the driver runs isolated (-I), without its
# own directory or PYTHONPATH on sys.path, and imports the shared module and the bootstrap.
RUN echo /opt/subject \
        > "$(python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/canitrace-subject.pth"
COPY --from=shared canitrace_driver.py /opt/subject/
COPY --from=setup . /opt/subject/
COPY driver.py /opt/subject/
ENV CANITRACE_LAYER=${LAYER}
