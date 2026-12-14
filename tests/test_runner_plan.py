import re
from dataclasses import replace
from pathlib import Path

import pytest

from canitrace.catalogue import RUNTIMES, load_subject, subject_ids
from canitrace.measure import _spec  # pyright: ignore[reportPrivateUsage]
from canitrace.runner import launcher, obi, policy
from canitrace.runner.launcher import LAUNCHERS
from canitrace.runner.plan import (
    COLLECTOR_CONFIG,
    DUMMY_API_KEY,
    LABEL,
    SERVICE_NAME,
    ObiInputs,
    Plan,
    PlanError,
    SetupFile,
    collector_config,
    make_plan,
    parse_pins,
    pinned_images,
    subject_env,
)
from tests.runner_helpers import IMAGE_ID, RUN_ID, make_inputs, make_spec

OBI_IMAGE = "otel/ebpf-instrument:v1@sha256:" + "ef" * 32

ROLES = ("mock", "collector", "subject")


@pytest.fixture
def plan(tmp_path: Path) -> Plan:
    return make_plan(make_spec(), make_inputs(tmp_path))


def argv_of(plan_: Plan, role: str) -> list[str]:
    return list({c.role: c for c in plan_.containers}[role].argv)


def test_network_is_internal_and_labelled(plan: Plan) -> None:
    assert plan.network == f"canitrace-{RUN_ID}"
    assert plan.network_argv[:3] == ("docker", "network", "create")
    assert "--internal" in plan.network_argv
    assert f"--label={LABEL}={RUN_ID}" in plan.network_argv
    assert plan.network_argv[-1] == plan.network
    assert policy.network_violations(plan.network_argv, plan.label) == []


@pytest.mark.parametrize("role", ROLES)
def test_every_container_meets_the_policy(plan: Plan, role: str) -> None:
    argv = argv_of(plan, role)
    assert policy.violations(argv, role, plan.network) == []
    assert f"--label={plan.label}" in argv
    assert f"--network={plan.network}" in argv
    assert f"--hostname={role}" in argv


def test_topology(plan: Plan) -> None:
    mock, collector, subject = (argv_of(plan, role) for role in ROLES)
    assert "--network-alias=mock" in mock
    assert "--network-alias=collector" in collector
    assert [a for a in subject if a.startswith("--mount")] == []
    assert subject[-1] == IMAGE_ID
    assert collector[-1] == f"--config={COLLECTOR_CONFIG}"
    assert mock[mock.index("canitrace-mock:test") + 1 :][:3] == ["python", "-m", "canitrace.mock"]
    assert "--scenario=chat.basic" in mock
    writable = [a for a in mock + collector if a.startswith("--mount") and "readonly" not in a]
    assert sorted(re.sub(r".*dst=", "", a) for a in writable) == [
        "/evidence/mock-journal.jsonl",
        "/evidence/otlp-logs.jsonl",
        "/evidence/otlp-metrics.jsonl",
        "/evidence/otlp-traces.jsonl",
    ]


def test_subject_environment() -> None:
    env = dict(subject_env(make_spec()))
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://collector:4318"
    assert env["OPENAI_BASE_URL"] == "http://mock:8080/v1"
    assert env["OPENAI_API_KEY"] == DUMMY_API_KEY
    assert env["HOME"] == "/tmp"  # noqa: S108
    assert env["OTEL_SERVICE_NAME"] == "example"
    assert env["EXAMPLE_FLAG"] == "true"


def test_subject_is_told_the_scenario_and_its_request_model() -> None:
    env = dict(subject_env(make_spec(scenario_id="chat.error")))
    assert env["CANITRACE_SCENARIO"] == "chat.error"
    assert env["CANITRACE_SCENARIO_VERSION"] == "1"
    assert env["CANITRACE_REQUEST_MODEL"] == "mock-chat"


@pytest.mark.parametrize("role", ROLES)
def test_dropping_any_hardening_flag_is_caught(plan: Plan, role: str) -> None:
    argv = argv_of(plan, role)
    for flag in policy.hardening(role, plan.network):
        weakened = [a for a in argv if a != flag]
        assert f"missing {flag}" in policy.violations(weakened, role, plan.network), flag


FORBIDDEN = [
    "--privileged",
    "--cap-add=NET_ADMIN",
    "--network=host",
    "--net=host",
    "--pid=host",
    "--ipc=host",
    "--uts=host",
    "--userns=host",
    "--cgroupns=host",
    "--security-opt=seccomp=unconfined",
    "--security-opt=apparmor=unconfined",
    "--security-opt=label=disable",
    "--device=/dev/kvm",
    "--publish=8080:8080",
    "--publish-all",
    "--runtime=runc",
    "--sysctl=net.ipv4.ip_forward=1",
    "--volume=/var/run/docker.sock:/var/run/docker.sock",
    "-v",
    "--mount=type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,readonly",
    "--user=0:0",
    "--user=root",
    "--env=HOST_SECRET",
    "--tmpfs=/run",
    "--memory=64g",
]


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("extra", FORBIDDEN)
def test_forbidden_flags_are_caught(plan: Plan, role: str, extra: str) -> None:
    argv = argv_of(plan, role)
    tampered = [*argv[:2], extra, *argv[2:]]
    assert policy.violations(tampered, role, plan.network) != []


def test_root_user_is_caught_even_alone(plan: Plan) -> None:
    argv = [a if not a.startswith("--user=") else "--user=0" for a in argv_of(plan, "subject")]
    problems = policy.violations(argv, "subject", plan.network)
    assert "containers must not run as root: --user=0" in problems


def test_mount_rules(plan: Plan) -> None:
    mount = "--mount=type=bind,src=/data,dst=/data"
    for role in ("mock", "collector"):
        argv = argv_of(plan, role)
        problems = policy.violations([*argv[:2], mount, *argv[2:]], role, plan.network)
        assert any("writable mounts only under /evidence/" in p for p in problems)
    argv = argv_of(plan, "subject")
    readonly = "--mount=type=bind,src=/data,dst=/data,readonly"
    problems = policy.violations([*argv[:2], readonly, *argv[2:]], "subject", plan.network)
    assert any("the subject gets no mounts" in p for p in problems)


def test_network_must_be_internal(plan: Plan) -> None:
    argv = [a for a in plan.network_argv if a != "--internal"]
    assert policy.network_violations(argv, plan.label) == ["missing --internal"]
    opened = [*plan.network_argv[:3], "--opt=foo", *plan.network_argv[3:]]
    assert policy.network_violations(opened, plan.label) != []


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"run_id": "not-a-uuid"}, "run_id must be a lowercase UUID"),
        ({"timeout_seconds": 0}, "timeout_seconds must be between"),
        ({"layer_config": {"OPENAI_BASE_URL": "http://elsewhere"}}, "must not override"),
        ({"layer_config": {"OTEL_EXPORTER_OTLP_ENDPOINT": "x"}}, "must not override"),
        ({"layer_config": {"CANITRACE_SCENARIO": "chat.error"}}, "must not override"),
        ({"layer_config": {"CANITRACE_LAYER": "L3"}}, "must not override"),
        ({"layer_config": {"bad name": "x"}}, "not an environment variable name"),
    ],
)
def test_bad_specs_are_refused(tmp_path: Path, overrides: dict[str, object], problem: str) -> None:
    with pytest.raises(PlanError, match=problem):
        make_plan(make_spec(**overrides), make_inputs(tmp_path))


def test_subject_must_be_an_image_id(tmp_path: Path) -> None:
    with pytest.raises(PlanError, match="sha256 image id"):
        make_plan(make_spec(), make_inputs(tmp_path, subject_image_id="example-sdk:latest"))


def test_mount_paths_must_be_plain(tmp_path: Path) -> None:
    with pytest.raises(PlanError, match="without commas"):
        make_plan(make_spec(), make_inputs(tmp_path, src_dir=tmp_path / "a,b"))
    with pytest.raises(PlanError, match="absolute"):
        make_plan(make_spec(), make_inputs(tmp_path, src_dir=Path("relative")))


def test_collector_config_writes_each_signal_to_its_file() -> None:
    config = collector_config()
    assert set(config) == {"receivers", "exporters", "extensions", "service"}
    protocols = config["receivers"]["otlp"]["protocols"]
    assert protocols == {"grpc": {"endpoint": "0.0.0.0:4317"}, "http": {"endpoint": "0.0.0.0:4318"}}
    pipelines = config["service"]["pipelines"]
    assert set(pipelines) == {"traces", "metrics", "logs"}
    for signal, pipeline in pipelines.items():
        assert pipeline == {"receivers": ["otlp"], "exporters": [f"file/{signal}"]}
        exporter = config["exporters"][f"file/{signal}"]
        assert exporter == {"path": f"/evidence/otlp-{signal}.jsonl", "format": "json"}
    assert config["service"]["extensions"] == ["health_check"]


def test_images_are_pinned_by_digest() -> None:
    images = pinned_images()
    assert set(images) == {"collector", "gradle", "java", "node", "obi", "python"}
    for image in images.values():
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", image.digest)
        assert image.reference == f"{image.name}:{image.tag}@{image.digest}"
    assert images["collector"].name == "otel/opentelemetry-collector-contrib"
    assert images["obi"].name == "otel/ebpf-instrument"
    assert images["node"].name == "node"


def test_every_runtime_has_a_pinned_image() -> None:
    """Each runtime's image is pinned under its own name (ADR-0026)."""
    assert set(RUNTIMES) <= set(pinned_images())


DIGEST = "sha256:" + "0" * 64


def test_pins_parse_name_tag_digest_and_key() -> None:
    text = f"# comment\n\nFROM ghcr.io/org/img:1.2-slim@{DIGEST} AS base-image\n"
    image = parse_pins(text)["base-image"]
    assert (image.name, image.tag, image.digest) == ("ghcr.io/org/img", "1.2-slim", DIGEST)


@pytest.mark.parametrize(
    "line",
    [
        "FROM python:3.14-slim AS python",  # no digest
        f"FROM python@{DIGEST} AS python",  # no tag
        f"FROM python:3.14-slim@{DIGEST}",  # no key
        f"FROM --platform=linux/amd64 python:3.14-slim@{DIGEST} AS python",
        "RUN true",
    ],
)
def test_pins_refuse_anything_but_a_full_pin(line: str) -> None:
    with pytest.raises(ValueError, match="not a pin"):
        parse_pins(line)


def test_pins_refuse_a_key_twice() -> None:
    line = f"FROM python:3.14-slim@{DIGEST} AS python\n"
    with pytest.raises(ValueError, match="pinned twice"):
        parse_pins(line * 2)


# --- the declared start and bootstrap (ADR-0029) -----------------------------------------------

BOOTSTRAP = SetupFile("subjects/example-sdk/L0/telemetry.py", "d" * 64)


def test_without_a_start_the_subject_runs_its_images_command(plan: Plan) -> None:
    subject = argv_of(plan, "subject")
    assert not any(a.startswith("--entrypoint") for a in subject)
    assert subject[-1] == IMAGE_ID


def test_the_subject_runs_the_declared_start(tmp_path: Path) -> None:
    spec = make_spec(layer_start="opentelemetry-instrument python {entrypoint}")
    subject = argv_of(make_plan(spec, make_inputs(tmp_path)), "subject")
    assert "--entrypoint=opentelemetry-instrument" in subject
    assert subject[subject.index(IMAGE_ID) + 1 :] == [
        "python",
        "-P",
        "-B",
        "/opt/subject/driver.py",
    ]


def test_an_unrunnable_start_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PlanError, match="must run python once"):
        make_plan(make_spec(layer_start="ruby {entrypoint}"), make_inputs(tmp_path))


def test_a_python_bootstrap_is_named_for_the_driver_to_import() -> None:
    env = dict(subject_env(make_spec(layer_start="python {entrypoint}", layer_files=(BOOTSTRAP,))))
    assert env[launcher.BOOTSTRAP_ENV] == "telemetry"
    assert launcher.BOOTSTRAP_ENV not in dict(subject_env(make_spec()))


def test_the_sandbox_names_the_service_unless_the_layer_does() -> None:
    assert dict(subject_env(make_spec(layer_config={})))["OTEL_SERVICE_NAME"] == SERVICE_NAME
    names = [n for n, _ in subject_env(make_spec()) if n == "OTEL_SERVICE_NAME"]
    assert names == ["OTEL_SERVICE_NAME"]


def _catalogue_layers() -> list[tuple[str, str]]:
    return [(s, layer) for s in subject_ids() for layer in load_subject(s).layers]


@pytest.mark.parametrize(("subject_id", "layer_id"), _catalogue_layers())
def test_every_catalogue_layer_runs_exactly_its_declared_setup(
    tmp_path: Path, subject_id: str, layer_id: str
) -> None:
    """The spec measure builds from the catalogue starts the subject with the layer's declared
    start, and nothing in the plan adds to it but the runtime's harness flags (ADR-0029)."""
    subject = load_subject(subject_id)
    layer = subject.layers[layer_id]
    spec = _spec(subject, layer, subject.scenarios[0], "unused", 0, 1, 60)
    assert (spec.layer_start, spec.layer_files) == (layer.start, layer.files)
    inputs = make_inputs(tmp_path)
    if layer_id == obi.LAYER:
        inputs = replace(inputs, obi=ObiInputs(OBI_IMAGE, tmp_path / "obi.yaml", ()))
    subject_argv = argv_of(make_plan(spec, inputs), "subject")
    launched = subject_argv[subject_argv.index(IMAGE_ID) + 1 :]
    command = launcher.command(subject.runtime_name, layer.start)
    runtime = LAUNCHERS[subject.runtime_name]
    harness = set(runtime.flags + runtime.wrapped_flags)
    as_declared = [
        runtime.entrypoint if w == launcher.ENTRYPOINT else w for w in layer.start.split(" ")
    ]
    assert [w for w in command if w not in harness] == as_declared
    if layer_id == obi.LAYER:  # behind the gate, which runs the same command
        assert launched[-len(command) :] == list(command)
    else:
        assert f"--entrypoint={command[0]}" in subject_argv
        assert launched == list(command[1:])
    env = dict(subject_env(spec))
    if subject.runtime_name == "python" and layer.bootstrap is not None:
        assert env[launcher.BOOTSTRAP_ENV] == layer.bootstrap.stem
