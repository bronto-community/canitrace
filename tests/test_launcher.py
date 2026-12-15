"""The shared launcher: a layer's declared start becomes the subject's command (ADR-0029)."""

import pytest

from canitrace.runner import launcher

HOOK = "--experimental-loader=@opentelemetry/instrumentation/hook.mjs"


def test_python_runs_the_driver_isolated() -> None:
    assert launcher.command("python", "python {entrypoint}") == (
        "python",
        "-I",
        "-B",
        "/opt/subject/driver.py",
    )


def test_python_under_a_launcher_keeps_its_pythonpath() -> None:
    """opentelemetry-instrument works through PYTHONPATH, which -I would ignore."""
    assert launcher.command("python", "opentelemetry-instrument python {entrypoint}") == (
        "opentelemetry-instrument",
        "python",
        "-P",
        "-B",
        "/opt/subject/driver.py",
    )


def test_node_runs_the_start_as_declared() -> None:
    start = f"node {HOOK} --import ./telemetry.mjs {{entrypoint}}"
    assert launcher.command("node", start) == (
        "node",
        HOOK,
        "--import",
        "./telemetry.mjs",
        "/opt/subject/driver.mjs",
    )


def test_java_runs_the_application_jar_as_declared() -> None:
    start = "java -javaagent:opentelemetry-javaagent.jar -jar {entrypoint}"
    assert launcher.command("java", start) == (
        "java",
        "-javaagent:opentelemetry-javaagent.jar",
        "-jar",
        "/opt/subject/app.jar",
    )


@pytest.mark.parametrize(
    ("runtime", "start", "problem"),
    [
        ("python", "python", "must end with {entrypoint}"),
        ("python", "python {entrypoint} {entrypoint}", "must end with {entrypoint}, once"),
        ("python", "python3 {entrypoint}", "must run python once"),
        ("python", "python python {entrypoint}", "must run python once"),
        ("python", "python -c $(id) {entrypoint}", "not plain arguments"),
        ("node", "node; rm {entrypoint}", "not plain arguments"),
        ("java", "javaw -jar {entrypoint}", "must run java once"),
        ("ruby", "ruby {entrypoint}", "no launcher"),
    ],
)
def test_a_start_that_cannot_run_is_refused(runtime: str, start: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        launcher.command(runtime, start)
    assert any(problem in p for p in launcher.start_problems(runtime, start, None))


def test_node_preloads_its_bootstrap_and_nothing_else() -> None:
    start = "node --import ./telemetry.mjs {entrypoint}"
    assert launcher.start_problems("node", start, "telemetry.mjs") == []
    assert launcher.start_problems("node", "node {entrypoint}", "telemetry.mjs")
    assert launcher.start_problems("node", start, None)
    assert launcher.start_problems("node", start, "setup.mjs")
    assert launcher.start_problems("node", "node ./telemetry.mjs {entrypoint}", "telemetry.mjs")
    assert launcher.start_problems("node", start.replace(".mjs", ".js"), "telemetry.js")


def test_python_imports_its_bootstrap_so_start_names_no_file() -> None:
    assert launcher.start_problems("python", "python {entrypoint}", "telemetry.py") == []
    assert launcher.start_problems("python", "python ./telemetry.py {entrypoint}", "telemetry.py")
    assert launcher.start_problems("python", "python {entrypoint}", "telemetry.mjs")
    assert launcher.start_problems("python", "python {entrypoint}", "set-up.py")


def test_java_reads_its_bootstrap_from_the_working_directory() -> None:
    """Spring Boot reads application.properties from the working directory (ADR-0032): start
    names no file, and the bootstrap has that name."""
    start = "java -jar {entrypoint}"
    assert launcher.start_problems("java", start, "application.properties") == []
    assert launcher.start_problems("java", start, None) == []
    assert launcher.start_problems("java", start, "telemetry.properties")
    assert launcher.start_problems("java", start, "application.yaml")
    assert launcher.start_problems(
        "java", "java -jar ./application.properties {entrypoint}", "application.properties"
    )
    assert launcher.bootstrap_env("java", ["application.properties"]) == []


def test_java_compiles_a_set_up_class_bootstrap() -> None:
    """A plain Java application's set-up is a class compiled into it, in the package telemetry
    (ADR-0032's 2026-12-14 amendment): any name ending in .java, start names no file, and the
    driver loads the class by the name the environment gives, as Python's imports its module."""
    start = "java -jar {entrypoint}"
    assert launcher.start_problems("java", start, "Telemetry.java") == []
    assert launcher.start_problems("java", "java -jar ./Telemetry.java {entrypoint}", "X.java")
    assert launcher.start_problems("node", "node --import ./x.java {entrypoint}", "x.java")
    assert launcher.bootstrap_env("java", ["Telemetry.java"]) == [
        (launcher.BOOTSTRAP_ENV, "Telemetry")
    ]


def test_python_and_a_java_set_up_class_need_their_bootstrap_named() -> None:
    assert launcher.bootstrap_env("python", ["telemetry.py"]) == [
        (launcher.BOOTSTRAP_ENV, "telemetry")
    ]
    assert launcher.bootstrap_env("python", []) == []
    assert launcher.bootstrap_env("node", ["telemetry.mjs"]) == []
    with pytest.raises(ValueError, match="at most one"):
        launcher.bootstrap_env("python", ["a.py", "b.py"])
