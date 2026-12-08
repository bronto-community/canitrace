# A subject image for openai-python (ADR-0013): the pinned Python image, one layer's locked
# requirements installed by hash, the driver and its launcher. PYTHON_IMAGE is the pinned reference
# from src/canitrace/runner/images.Dockerfile and LAYER the layer id; canitrace.measure passes both.
ARG PYTHON_IMAGE
FROM ${PYTHON_IMAGE}
ARG LAYER
COPY ${LAYER}/requirements.txt /opt/subject/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        --no-deps --require-hashes --only-binary=:all: -r /opt/subject/requirements.txt
COPY driver.py launch.sh /opt/subject/
ENV CANITRACE_LAYER=${LAYER}
ENTRYPOINT ["/bin/sh", "/opt/subject/launch.sh"]
