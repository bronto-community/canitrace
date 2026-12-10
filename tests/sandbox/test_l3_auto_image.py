"""L3-auto images hold exactly the zero-code bundle bootstrap chooses (ADR-0019).

The layer's requirements.in is generated from ``opentelemetry-bootstrap -a requirements``
(tools/bootstrap_requirements.py) and installed from a hashed lock. Run inside the built image,
offline, bootstrap must print the same list: the lock installed what bootstrap would install,
and nothing was added to or left out of it by hand.
"""

import pytest

from canitrace.catalogue import load_subject, subject_ids
from canitrace.measure import ensure_subject_image
from tests.sandbox.docker_helpers import docker
from tools.bootstrap_requirements import LAYER, bootstrap_section

pytestmark = pytest.mark.docker

SUBJECTS = [
    s
    for s in subject_ids()
    if LAYER in load_subject(s).layers and load_subject(s).runtime_name == "python"
]
"""Python subjects: Node.js's bundle is one npm package, pinned by its lock (ADR-0026)."""


@pytest.mark.parametrize("subject", SUBJECTS)
def test_bootstrap_in_the_image_lists_the_locked_bundle(subject: str) -> None:
    catalogue = load_subject(subject)
    layer = catalogue.layers[LAYER]
    image = ensure_subject_image(catalogue, layer)
    done = docker(
        "run", "--rm", "--network=none", "--entrypoint=opentelemetry-bootstrap", image,
        "-a", "requirements",
    )  # fmt: skip
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    printed = [line.strip() for line in done.stdout.decode().splitlines() if line.strip()]
    assert printed == bootstrap_section(layer.lock.with_suffix(".in").read_text("utf-8"))
