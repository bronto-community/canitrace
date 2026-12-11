"""Pure planning: one run's inputs become the exact docker argv of every step (ADR-0012).

Nothing here touches Docker, the network or the clock; host-specific values (the resolved
subject image, the built mock image, paths) come in as ``Inputs``. Every plan is checked against
the hardening policy before it is returned.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

from canitrace.rubric import DEFAULT_API, load_scenario
from canitrace.runner import launcher, obi, policy

LABEL = "canitrace.run_id"
MOCK_PORT = 8080
OTLP_HTTP_PORT = 4318
OTLP_GRPC_PORT = 4317
HEALTH_PORT = 13133
DUMMY_API_KEY = "sk-canitrace-dummy-key-not-a-secret"
"""Deliberately fake: the mock ignores it and never journals it."""
DUMMY_AWS_ACCESS_KEY_ID = "AKIDCANITRACEDUMMY"
DUMMY_AWS_SECRET_ACCESS_KEY = "canitrace-dummy-secret-not-a-secret"  # noqa: S105 (fake)
"""Deliberately fake AWS credentials: the SDK signs with them, the mock checks no signature."""
AWS_REGION = "us-east-1"
AZURE_OPENAI_API = "azure.ai.openai.chat_completions"
AZURE_OPENAI_HOST = "canitrace.openai.azure.com"
"""The mock's second name for Azure OpenAI subjects, shaped like a resource's endpoint host
(``<resource>.openai.azure.com``), so that the subject calls what looks like Azure. It is a
network alias on the run's internal network, which has no DNS beyond it and no egress: no
request can reach Azure (ADR-0025)."""

EVIDENCE_DIR = "/evidence"
SRC_DIR = "/opt/canitrace/src"
COLLECTOR_CONFIG = "/etc/canitrace/collector.yaml"
MOCK_READY_FILE = "/tmp/canitrace-mock-ready.json"  # noqa: S108 (a private tmpfs in the mock)
STOP_SECONDS = 20

OTLP_FILES: Mapping[str, str] = {
    "traces": "otlp-traces.jsonl",
    "metrics": "otlp-metrics.jsonl",
    "logs": "otlp-logs.jsonl",
}
JOURNAL_FILE = "mock-journal.jsonl"
WRITABLE_FILES = (*OTLP_FILES.values(), JOURNAL_FILE)
"""Evidence files a sandbox container writes. The runner creates them before the run."""

RESERVED_ENV = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_BASE_URL",
        "AWS_ACCESS_KEY_ID",
        "AWS_DEFAULT_REGION",
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
        "AWS_REGION",
        "AWS_SECRET_ACCESS_KEY",
        "AZURE_OPENAI_AD_TOKEN",
        "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_ENDPOINT",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GEMINI_BASE_URL",
        "GOOGLE_GENAI_API_VERSION",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "HOME",
        "OPENAI_API_KEY",
        "OPENAI_API_VERSION",
        "OPENAI_BASE_URL",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
    }
)
SERVICE_NAME_ENV = "OTEL_SERVICE_NAME"
SERVICE_NAME = "canitrace-driver"
"""The service name the sandbox gives a subject (OTEL_SERVICE_NAME) unless its layer sets one."""
RESERVED_PREFIX = "CANITRACE_"
"""Variables the harness gives the subject (the scenario to drive) and its image (the layer)."""
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_TIMEOUT_SECONDS = 3600


type Config = str | int | bool


class PlanError(ValueError):
    """A run cannot be planned, or its plan would break the hardening policy."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Package:
    ecosystem: str
    name: str
    version: str

    def document(self) -> dict[str, str]:
        return {"ecosystem": self.ecosystem, "name": self.name, "version": self.version}


@dataclass(frozen=True)
class SetupFile:
    """A file of a layer's declared setup (its bootstrap), as measured (ADR-0029)."""

    path: str
    """Its path in the repository, ``subjects/...``."""
    sha256: str

    @property
    def name(self) -> str:
        """The file's name, which it also has in the image and in a user's project."""
        return self.path.rsplit("/", 1)[-1]

    def document(self) -> dict[str, str]:
        return {"path": self.path, "sha256": self.sha256}


@dataclass(frozen=True)
class RunSpec:
    """Everything that defines one run. The image is resolved to its digest before planning."""

    run_id: str
    image: str
    subject_id: str
    subject_language: str
    subject_package: Package
    runtime_name: str
    runtime_version: str
    scenario_id: str
    scenario_version: int
    layer_id: str
    lock_path: Path
    lock_format: str
    layer_packages: tuple[Package, ...] = ()
    layer_config: Mapping[str, Config] = field(default_factory=dict[str, Config])
    repeat_index: int = 0
    repeat_of: int = 1
    timeout_seconds: int = 300
    scenario_api: str = DEFAULT_API
    """The provider protocol the mock speaks and the subject calls (ADR-0018)."""
    layer_start: str | None = None
    """The layer's declared start command, ``{entrypoint}`` for the driver (ADR-0029). None runs
    the image's own entrypoint (the sandbox probe; every catalogue layer declares one)."""
    layer_files: tuple[SetupFile, ...] = ()
    """The layer's declared bootstrap file, if it has one, which its image contains."""


@dataclass(frozen=True)
class ObiInputs:
    """What the OBI sidecar of layer OBI needs (ADR-0021), resolved by the runner."""

    image: str
    """The pinned OBI image, ``name:tag@digest``."""
    config: Path
    """OBI's configuration file on the host, mounted read-only."""
    subject_command: tuple[str, ...]
    """The subject image's own entrypoint and command, which the gate runs when the spec
    declares no start command."""


@dataclass(frozen=True)
class Inputs:
    """Host-specific values a plan needs, resolved by the runner."""

    subject_image_id: str
    mock_image: str
    collector_image: str
    src_dir: Path
    run_dir: Path
    collector_config: Path
    obi: ObiInputs | None = None
    """Given for layer OBI only."""
    owner_labels: tuple[str, ...] = ()
    """``key=value`` labels naming the process that runs the plan, put on every container and
    the network, so a sweep can tell a live run from a leftover (runner.sweep)."""


@dataclass(frozen=True)
class Container:
    role: str
    name: str
    argv: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    run_id: str
    network: str
    network_argv: tuple[str, ...]
    mock: Container
    collector: Container
    subject: Container
    obi: Container | None = None
    """The OBI sidecar, for layer OBI only. Created once the subject runs, as it joins the
    subject's PID namespace."""

    @property
    def sandbox(self) -> tuple[Container, Container, Container]:
        """The containers every run has, created before anything starts."""
        return (self.mock, self.collector, self.subject)

    @property
    def containers(self) -> tuple[Container, ...]:
        return self.sandbox if self.obi is None else (*self.sandbox, self.obi)

    @property
    def label(self) -> str:
        return f"{LABEL}={self.run_id}"


@dataclass(frozen=True)
class Image:
    name: str
    tag: str
    digest: str

    @property
    def reference(self) -> str:
        """``name:tag@digest``. Docker resolves the digest, the tag is only for people."""
        return f"{self.name}:{self.tag}@{self.digest}"


_PIN = re.compile(
    r"FROM\s+(?P<name>[^\s:@]+):(?P<tag>[^\s@]+)@(?P<digest>sha256:[0-9a-f]{64})"
    r"\s+AS\s+(?P<key>[a-z][a-z0-9-]*)"
)


def parse_pins(text: str) -> dict[str, Image]:
    """``FROM name:tag@digest AS key`` lines of ``images.Dockerfile``; anything else but comments
    and blank lines is refused, so a pin that loses its digest fails loudly."""
    images: dict[str, Image] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _PIN.fullmatch(stripped)
        if match is None:
            raise ValueError(f"images.Dockerfile:{number}: not a pin by tag and digest: {stripped}")
        key = match["key"]
        if key in images:
            raise ValueError(f"images.Dockerfile:{number}: {key} is pinned twice")
        images[key] = Image(name=match["name"], tag=match["tag"], digest=match["digest"])
    return images


@cache
def pinned_images() -> dict[str, Image]:
    """The pinned images (Python, the collector, OBI), from ``images.Dockerfile``."""
    return parse_pins(files("canitrace.runner").joinpath("images.Dockerfile").read_text("utf-8"))


def env_value(value: Config) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def spec_problems(spec: RunSpec) -> list[str]:
    """Problems the run manifest schema cannot see. The manifest is validated as well."""
    problems: list[str] = []
    if not _UUID.match(spec.run_id):
        problems.append("run_id must be a lowercase UUID")
    if not 1 <= spec.timeout_seconds <= MAX_TIMEOUT_SECONDS:
        problems.append(f"timeout_seconds must be between 1 and {MAX_TIMEOUT_SECONDS}")
    if spec.layer_start is not None:
        try:
            launcher.command(spec.runtime_name, spec.layer_start)
        except ValueError as error:
            problems.append(str(error))
    for name in spec.layer_config:
        if not _ENV_NAME.match(name):
            problems.append(f"layer config {name!r} is not an environment variable name")
        elif name in RESERVED_ENV or name.startswith(RESERVED_PREFIX):
            problems.append(f"layer config must not override {name}")
    return problems


def _provider_wiring(api: str) -> list[tuple[str, str]]:
    """Where the subject's provider SDK finds the mock, by its own environment variables.

    The OpenAI SDK appends paths to a base URL ending in /v1, the Anthropic SDK to the bare host.
    The AWS SDKs read a per-service endpoint (``AWS_ENDPOINT_URL_<SERVICE>``), credentials and a
    region from the environment; they sign every request (SigV4), which the mock does not check
    (ADR-0022). boto3 reads the region from AWS_DEFAULT_REGION, the JavaScript SDK only from
    AWS_REGION, so both are set to the same region (ADR-0026's 2026-12-10 amendment). The Google
    GenAI SDK reads the Gemini API's base URL from GOOGLE_GEMINI_BASE_URL and appends
    ``/v1/models/...``, and its key from GEMINI_API_KEY (ADR-0023). GOOGLE_API_KEY,
    which the SDK prefers, the API version and the switch to Vertex AI are reserved, so that no
    layer can point the SDK elsewhere. An Azure OpenAI driver builds its OpenAI client from the
    resource endpoint and key, AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_API_KEY, as Microsoft's
    samples do; the endpoint is the mock under its Azure-shaped name (ADR-0025). The variables
    the SDK's AzureOpenAI client reads (the Entra token and OPENAI_API_VERSION) are reserved too.
    """
    if api == AZURE_OPENAI_API:
        return [
            ("AZURE_OPENAI_API_KEY", DUMMY_API_KEY),
            ("AZURE_OPENAI_ENDPOINT", f"http://{mock_host(api)}:{MOCK_PORT}"),
        ]
    if api == "gcp.gemini.generate_content":
        return [
            ("GEMINI_API_KEY", DUMMY_API_KEY),
            ("GOOGLE_GEMINI_BASE_URL", f"http://mock:{MOCK_PORT}"),
        ]
    if api == "aws.bedrock.converse":
        return [
            ("AWS_ACCESS_KEY_ID", DUMMY_AWS_ACCESS_KEY_ID),
            ("AWS_DEFAULT_REGION", AWS_REGION),
            ("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", f"http://mock:{MOCK_PORT}"),
            ("AWS_REGION", AWS_REGION),
            ("AWS_SECRET_ACCESS_KEY", DUMMY_AWS_SECRET_ACCESS_KEY),
        ]
    if api == "anthropic.messages":
        return [
            ("ANTHROPIC_API_KEY", DUMMY_API_KEY),
            ("ANTHROPIC_BASE_URL", f"http://mock:{MOCK_PORT}"),
        ]
    return [("OPENAI_API_KEY", DUMMY_API_KEY), ("OPENAI_BASE_URL", f"http://mock:{MOCK_PORT}/v1")]


def mock_aliases(api: str) -> tuple[str, ...]:
    """The names the mock answers to on the run's network: ``mock``, and for Azure OpenAI also
    an Azure-shaped endpoint host (ADR-0025)."""
    return ("mock", AZURE_OPENAI_HOST) if api == AZURE_OPENAI_API else ("mock",)


def mock_host(api: str) -> str:
    """The name the subject calls the mock by: the last of its aliases."""
    return mock_aliases(api)[-1]


def subject_command(spec: RunSpec) -> tuple[str, ...]:
    """The subject's command from the layer's declared start (ADR-0029); empty without one."""
    if spec.layer_start is None:
        return ()
    return launcher.command(spec.runtime_name, spec.layer_start)


def subject_env(spec: RunSpec) -> list[tuple[str, str]]:
    """The subject's whole environment: the sandbox wiring, then the layer's configuration.

    The wiring tells a driver which scenario to run and the model to request (ADR-0013), where
    to export (the collector) and, unless the layer sets its own, the service name; and a Python
    driver which bootstrap module to import first (ADR-0029).
    """
    truth = load_scenario(spec.scenario_id, spec.scenario_version, spec.scenario_api)["truth"]
    wiring = sorted(
        [
            ("CANITRACE_REQUEST_MODEL", str(truth["request_model"])),
            ("CANITRACE_SCENARIO", spec.scenario_id),
            ("CANITRACE_SCENARIO_VERSION", str(spec.scenario_version)),
            ("HOME", "/tmp"),  # noqa: S108 (the private tmpfs, the only writable path)
            *_provider_wiring(spec.scenario_api),
            ("OTEL_EXPORTER_OTLP_ENDPOINT", f"http://collector:{OTLP_HTTP_PORT}"),
            *([] if SERVICE_NAME_ENV in spec.layer_config else [(SERVICE_NAME_ENV, SERVICE_NAME)]),
            *launcher.bootstrap_env(spec.runtime_name, [f.name for f in spec.layer_files]),
        ]
    )
    layer = sorted((name, env_value(value)) for name, value in spec.layer_config.items())
    return wiring + layer


def collector_config() -> dict[str, Any]:
    """Collector configuration: OTLP in, one JSON-lines file per signal out, nothing else.

    No batch processor, so nothing is held in memory between receiver and exporter. The file
    exporter buffers its writes and flushes them when the collector shuts down on SIGTERM, which
    is why the runner stops the collector before it reads the files.
    """
    exporters = {
        f"file/{signal}": {"path": f"{EVIDENCE_DIR}/{name}", "format": "json"}
        for signal, name in OTLP_FILES.items()
    }
    pipelines = {
        signal: {"receivers": ["otlp"], "exporters": [f"file/{signal}"]} for signal in OTLP_FILES
    }
    return {
        "receivers": {
            "otlp": {
                "protocols": {
                    "grpc": {"endpoint": f"0.0.0.0:{OTLP_GRPC_PORT}"},
                    "http": {"endpoint": f"0.0.0.0:{OTLP_HTTP_PORT}"},
                }
            }
        },
        "exporters": exporters,
        "extensions": {"health_check": {"endpoint": f"0.0.0.0:{HEALTH_PORT}"}},
        "service": {
            "extensions": ["health_check"],
            "pipelines": pipelines,
            "telemetry": {"metrics": {"level": "none"}},
        },
    }


def obi_config(spec: RunSpec) -> dict[str, Any]:
    """OBI's configuration for a run of layer OBI: export to the sandbox's collector."""
    return obi.config(runtime=spec.runtime_name, collector=f"http://collector:{OTLP_HTTP_PORT}")


def _base(role: str, name: str, plan_label: str, network: str, owner: tuple[str, ...]) -> list[str]:
    return [
        "docker",
        "create",
        f"--name={name}",
        f"--label={plan_label}",
        f"--label=canitrace.role={role}",
        *(f"--label={item}" for item in owner),
        f"--hostname={role}",
        *policy.hardening(role, network),
    ]


def _check_path(path: Path, problems: list[str]) -> str:
    text = str(path)
    if not path.is_absolute() or any(c in text for c in ',"\n'):
        problems.append(f"mount source must be absolute without commas or quotes: {text}")
    return text


def make_plan(spec: RunSpec, inputs: Inputs) -> Plan:
    """The docker argv of the network and of each container, checked against the policy."""
    problems = spec_problems(spec)
    if not _IMAGE_ID.match(inputs.subject_image_id):
        problems.append("the subject image must be given by its sha256 image id")
    src = _check_path(inputs.src_dir, problems)
    config = _check_path(inputs.collector_config, problems)
    evidence = {
        name: _check_path(inputs.run_dir / name, problems) for name in sorted(WRITABLE_FILES)
    }
    command: tuple[str, ...] = ()
    if not problems:
        command = subject_command(spec)
    if (spec.layer_id == obi.LAYER) != (inputs.obi is not None):
        problems.append("the OBI sidecar is given for layer OBI and only for it")
    elif inputs.obi is not None:
        _check_path(inputs.obi.config, problems)
        try:
            command = obi.gate_command(spec.runtime_name, command or inputs.obi.subject_command)
        except ValueError as error:
            problems.append(str(error))
    owner = inputs.owner_labels
    for item in owner:
        key, sep, value = item.partition("=")
        if not sep or not key.startswith("canitrace.owner.") or "\n" in value:
            problems.append(f"not an owner label: {item!r}")
    if problems:
        raise PlanError(problems)

    network = f"canitrace-{spec.run_id}"
    label = f"{LABEL}={spec.run_id}"
    network_argv = (
        "docker",
        "network",
        "create",
        "--internal",
        "--driver=bridge",
        f"--label={label}",
        *(f"--label={item}" for item in inputs.owner_labels),
        network,
    )

    mock_name = f"{network}-mock"
    mock = Container(
        "mock",
        mock_name,
        (
            *_base("mock", mock_name, label, network, owner),
            *(f"--network-alias={alias}" for alias in mock_aliases(spec.scenario_api)),
            f"--mount=type=bind,src={src},dst={SRC_DIR},readonly",
            f"--mount=type=bind,src={evidence[JOURNAL_FILE]},dst={EVIDENCE_DIR}/{JOURNAL_FILE}",
            f"--env=PYTHONPATH={SRC_DIR}",
            "--env=PYTHONDONTWRITEBYTECODE=1",
            inputs.mock_image,
            "python",
            "-m",
            "canitrace.mock",
            f"--scenario={spec.scenario_id}",
            f"--version={spec.scenario_version}",
            *([] if spec.scenario_api == DEFAULT_API else [f"--api={spec.scenario_api}"]),
            "--host=0.0.0.0",
            f"--port={MOCK_PORT}",
            f"--journal={EVIDENCE_DIR}/{JOURNAL_FILE}",
            f"--ready-file={MOCK_READY_FILE}",
        ),
    )

    collector_name = f"{network}-collector"
    otlp_mounts = [
        f"--mount=type=bind,src={evidence[name]},dst={EVIDENCE_DIR}/{name}"
        for name in OTLP_FILES.values()
    ]
    collector = Container(
        "collector",
        collector_name,
        (
            *_base("collector", collector_name, label, network, owner),
            "--network-alias=collector",
            f"--mount=type=bind,src={config},dst={COLLECTOR_CONFIG},readonly",
            *otlp_mounts,
            inputs.collector_image,
            f"--config={COLLECTOR_CONFIG}",
        ),
    )

    subject_name = policy.subject_name(network)
    subject = Container(
        "subject",
        subject_name,
        (
            *_base("subject", subject_name, label, network, owner),
            *([f"--entrypoint={command[0]}"] if command else []),
            *(f"--env={name}={value}" for name, value in subject_env(spec)),
            inputs.subject_image_id,
            *command[1:],
        ),
    )

    sidecar = None
    if inputs.obi is not None:
        obi_name = f"{network}-obi"
        sidecar = Container(
            "obi",
            obi_name,
            (
                *_base("obi", obi_name, label, network, owner),
                *policy.privileges("obi", network),
                f"--mount=type=bind,src={inputs.obi.config},dst={obi.CONFIG_FILE},readonly",
                f"--env=OTEL_EBPF_CONFIG_PATH={obi.CONFIG_FILE}",
                inputs.obi.image,
            ),
        )

    plan = Plan(spec.run_id, network, network_argv, mock, collector, subject, sidecar)
    found = policy.network_violations(plan.network_argv, label)
    for container in plan.containers:
        found += [
            f"{container.role}: {problem}"
            for problem in policy.violations(container.argv, container.role, network)
        ]
    if found:
        raise PlanError(found)
    return plan
