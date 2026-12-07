"""Every sandbox test needs Docker.

Skipped when no Docker daemon answers, unless CANITRACE_REQUIRE_DOCKER=1 (as in CI), which
turns a missing daemon into a failure.
"""

import os

import pytest

from tests.sandbox.docker_helpers import docker_problem


@pytest.fixture(scope="module", autouse=True)
def requires_docker() -> None:
    problem = docker_problem()
    if problem is None:
        return
    if os.environ.get("CANITRACE_REQUIRE_DOCKER") == "1":
        pytest.fail(problem)
    pytest.skip(problem)
