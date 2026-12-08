# A subject image for pydantic-ai-python (ADR-0013): the pinned Python image, one layer's locked
# requirements installed by hash, the driver, its launcher and the shared driver module.
# PYTHON_IMAGE is the pinned reference from src/canitrace/runner/images.Dockerfile and LAYER the
# layer id; canitrace.measure passes both, and subjects/_shared/python as the build context
# "shared".
ARG PYTHON_IMAGE
FROM ${PYTHON_IMAGE}
ARG LAYER
COPY ${LAYER}/requirements.txt /opt/subject/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        --no-deps --require-hashes --only-binary=:all: -r /opt/subject/requirements.txt
# The shared module goes into site-packages: the driver runs isolated (-I), without its own
# directory or PYTHONPATH on sys.path.
COPY --from=shared canitrace_driver.py /opt/subject/
RUN ln -s /opt/subject/canitrace_driver.py \
        "$(python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/canitrace_driver.py"
COPY driver.py launch.sh /opt/subject/
ENV CANITRACE_LAYER=${LAYER}
ENTRYPOINT ["/bin/sh", "/opt/subject/launch.sh"]
