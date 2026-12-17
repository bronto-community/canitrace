"""The subject catalogue: one directory per subject under ``subjects/`` (ADR-0013).

``subjects/<id>/subject.toml`` is a ``canitrace.subject/1`` document. Next to it are the files
its image is built from: a Dockerfile, a driver and one lock file per layer. Loading a subject
validates the document and checks it against those files: every lock exists inside the subject
directory, pins the subject's and the layer's packages at the declared versions, and keeps every
package of L0 at L0's version, so layers differ only in what they add.

Layer ``OBI`` (ADR-0021) is L0 with OBI next to it: it declares L0's lock and configuration and,
as its one package, the pinned OBI image; its runs use L0's image.

Each runtime has one lock format (ADR-0026): Python subjects lock with hashed ``requirements.txt``
files, Node.js subjects with npm's ``package-lock.json`` (lockfile version 3, every package with
its integrity hash), next to the ``package.json`` it was resolved from, and Java subjects with
Gradle's ``gradle.lockfile`` next to the ``build.gradle.kts`` it was resolved from and
``gradle/verification-metadata.xml``, the SHA-256 of every locked artifact (ADR-0032).

Each layer declares its setup as data (ADR-0029): ``start``, how the application starts, and,
when it has one, ``bootstrap``, the telemetry set-up file a user adds, in the subject directory
or shared by every subject of the runtime (``subjects/_shared/<runtime>/``). The runner starts
the driver with exactly that (``runner.launcher``) and records both in every run manifest.
"""

import dataclasses
import hashlib
import json
import re
import tomllib
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import canitrace
from canitrace.documents import DocumentError, validate
from canitrace.rubric import DEFAULT_API, scenario_apis, scenario_versions
from canitrace.runner import launcher, obi
from canitrace.runner.plan import Config, Package, SetupFile, pinned_images

Doc = dict[str, Any]

CATALOGUE_DIR = Path(canitrace.__file__).resolve().parents[2] / "subjects"
"""``subjects/`` of the checkout the harness runs from (the runner needs a checkout anyway)."""
SUBJECT_FILE = "subject.toml"
DOCKERFILE = "Dockerfile"
SHARED_DIR = "_shared"
"""Files every subject of a runtime shares: ``subjects/_shared/<runtime>/``."""
REPOSITORY_DIR = "subjects"
"""The catalogue's directory in the repository, which setup file paths start with."""
NATIVE_LAYERS = ("L0", "L1")

_PIN = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[^\s;\\]+)")
NODE_MODULES = "node_modules/"
NPM_LOCKFILE_VERSION = 3
NPM_MANIFEST = "package.json"
GRADLE_LOCK = "gradle.lockfile"
GRADLE_BUILD = "build.gradle.kts"
GRADLE_VERIFICATION = "gradle/verification-metadata.xml"
"""Gradle's dependency verification file, relative to the build's directory."""
GRADLE_RUNTIME_CONFIGURATION = "runtimeClasspath"
_GRADLE_ENTRY = re.compile(
    r"^(?P<group>[^:=\s]+):(?P<name>[^:=\s]+):(?P<version>[^:=\s]+)=(?P<configurations>\S*)$"
)
_GRADLE_NS = "{https://schema.gradle.org/dependency-verification}"


@dataclass(frozen=True)
class Pipeline:
    """An application's OpenTelemetry pipeline on a runtime (ADR-0027, ADR-0032)."""

    packages: tuple[str, ...]
    """The packages every layer's set-up file (or launcher) exports with, the same in every
    layer. A recipe installs them."""
    setup: str | None = None
    """What sets the pipeline up from the environment when a layer has no set-up file and its
    start command adds nothing (Spring Boot's starter); None when only a set-up file does."""


@dataclass(frozen=True)
class Runtime:
    """What a subject runtime needs from the harness (ADR-0026)."""

    ecosystem: str
    """Where the subject's and its layers' packages come from."""
    lock_format: str
    build_arg: str
    """The build argument that passes the pinned runtime image to the subject's Dockerfile."""
    pipelines: Mapping[str, Pipeline]
    """The application pipelines a subject of the runtime may use, by the name its
    ``runtime.pipeline`` gives; the first is the default."""
    build_images: Mapping[str, str] = dataclasses.field(default_factory=dict[str, str])
    """Further pinned images the Dockerfile builds with, by build argument: image key."""


RUNTIMES: Mapping[str, Runtime] = {
    "python": Runtime(
        ecosystem="pypi",
        lock_format="requirements-txt",
        build_arg="PYTHON_IMAGE",
        pipelines={
            "sdk": Pipeline(("opentelemetry-exporter-otlp-proto-http", "opentelemetry-sdk")),
        },
    ),
    "node": Runtime(
        ecosystem="npm",
        lock_format="npm-package-lock",
        build_arg="NODE_IMAGE",
        pipelines={
            "sdk": Pipeline(
                (
                    "@opentelemetry/api",
                    "@opentelemetry/exporter-logs-otlp-proto",
                    "@opentelemetry/exporter-metrics-otlp-proto",
                    "@opentelemetry/exporter-trace-otlp-proto",
                    "@opentelemetry/sdk-logs",
                    "@opentelemetry/sdk-metrics",
                    "@opentelemetry/sdk-node",
                )
            ),
        },
    ),
    # A framework subject runs in Spring Boot, whose starter is its pipeline; a plain SDK subject
    # runs in a plain Java application with the OpenTelemetry SDK's autoconfigure module, which a
    # set-up class initializes (ADR-0032 and its 2026-12-14 amendment).
    "java": Runtime(
        ecosystem="maven",
        lock_format="gradle-lockfile",
        build_arg="JAVA_IMAGE",
        build_images={"GRADLE_IMAGE": "gradle"},
        pipelines={
            "spring-boot": Pipeline(
                ("org.springframework.boot:spring-boot-starter-opentelemetry",),
                setup="Spring Boot's OpenTelemetry starter",
            ),
            "sdk": Pipeline(
                (
                    "io.opentelemetry:opentelemetry-exporter-otlp",
                    "io.opentelemetry:opentelemetry-sdk-extension-autoconfigure",
                )
            ),
        },
    ),
}


def pipeline(subject: "Subject") -> Pipeline:
    """The subject's application pipeline: its runtime's, as ``runtime.pipeline`` names it."""
    return RUNTIMES[subject.runtime_name].pipelines[subject.pipeline_name]


class CatalogueError(ValueError):
    """A catalogue entry is invalid or does not match its files."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class EnvSetting:
    """One environment variable and the value to set it to."""

    name: str
    value: str


ENV_ASSIGNMENT = re.compile(r"\b[A-Z][A-Z0-9_]*=")
"""An environment variable assignment in a content ``off`` text: such a switch needs ``off_env``."""


@dataclass(frozen=True)
class Content:
    """Whether a layer records prompts and replies, when its set-up file's code or the library's
    default decides it and no variable in ``config`` says (ADR-0029, amendment of 2026-12-14)."""

    captured: bool
    setting: str
    """The code in effect, for example ``InstrumentationSettings(include_content=True)``."""
    off: str | None = None
    """When ``captured``: the same code that turns recording off, for example
    ``InstrumentationSettings(include_content=False)``. A coding agent applies the recipe with it
    (ADR-0029, amendment of 2026-12-15)."""
    off_env: tuple[EnvSetting, ...] = ()
    """When the off switch is environment variables: every one to set, with its value. ``off``
    says the same in words, for example ``LANGSMITH_HIDE_INPUTS=true and
    LANGSMITH_HIDE_OUTPUTS=true``."""
    off_loses: tuple[str, ...] = ()
    """Rubric checks expected to fail with content off, because the off switch also drops what
    they check (LangSmith's LANGSMITH_HIDE_OUTPUTS drops token usage with the replies)."""


@dataclass(frozen=True)
class Family:
    """What the site's card names (ADR-0027): the SDK or framework, whatever its runtime."""

    id: str
    title: str
    kind: str
    """``sdk`` (a provider's SDK) or ``framework``."""


@dataclass(frozen=True)
class Layer:
    id: str
    description: str
    packages: tuple[Package, ...]
    config: Mapping[str, Config]
    lock: Path
    image_layer: str
    """The layer whose image its runs use: its own, except for OBI, which runs L0's."""
    start: str
    """How the application starts, ``{entrypoint}`` for its own file (ADR-0029)."""
    bootstrap: Path | None
    """The telemetry set-up file a user adds, if the layer has one (ADR-0029)."""
    files: tuple[SetupFile, ...]
    """``bootstrap`` as the run manifest records it: repository path and SHA-256."""
    content: Content | None = None
    """Message content recording decided in the set-up file, if declared."""


@dataclass(frozen=True)
class Subject:
    id: str
    title: str
    family: Family
    language: str
    package: Package
    runtime_name: str
    runtime_image: str
    """The key of the runtime's pinned image in ``runner/images.Dockerfile``."""
    pipeline_name: str
    """The runtime's application pipeline the subject runs with (``runtime.pipeline``)."""
    lock_format: str
    scenarios: tuple[str, ...]
    layers: Mapping[str, Layer]
    not_applicable: Mapping[str, str]
    """Declared not applicable: check id to the reviewed reason."""
    directory: Path
    skipped: Mapping[str, str] = dataclasses.field(default_factory=dict[str, str])
    """Scenarios the subject does not run: scenario id to the reviewed reason (ADR-0033)."""
    api: str = DEFAULT_API
    """The provider API its driver calls, which the mock speaks (ADR-0018)."""
    lookup_hint: str | None = None
    """How to tell this subject from others behind the same package (ADR-0027)."""
    lookup_also: tuple[str, ...] = ()
    """Further package names, normalised, that lead to this subject (ADR-0027)."""
    agent_entrypoint: str = "agent"
    """What the agent.loop driver invokes: an agent, or a workflow the application defines,
    which rubric v2's agent.operation expects as invoke_workflow (ADR-0033)."""
    beta: Mapping[str, str] = dataclasses.field(default_factory=dict[str, str])
    """Scenarios whose driver uses an API under a beta namespace: scenario id to that API. Their
    results are pre-release (ADR-0033, ADR-0020)."""

    def layer(self, layer_id: str) -> Layer:
        if layer_id not in self.layers:
            raise CatalogueError(
                [f"{self.id} has no layer {layer_id}; it has {sorted(self.layers)}"]
            )
        return self.layers[layer_id]

    def not_applicable_for(self, checks: Iterable[str]) -> frozenset[str]:
        """The declared checks among ``checks``, the checks of one scenario."""
        return frozenset(self.not_applicable) & frozenset(checks)


def normalise(name: str) -> str:
    """A PyPI project name in its normalised form (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_pins(text: str) -> dict[str, str]:
    """``name==version`` pins of a requirements file, by normalised name."""
    pins: dict[str, str] = {}
    for line in text.splitlines():
        match = _PIN.match(line.strip())
        if match:
            pins[normalise(match["name"])] = match["version"]
    return pins


def npm_lock_pins(text: str) -> dict[str, str]:
    """Versions of an npm ``package-lock.json``, by install path below the first
    ``node_modules/``: ``@scope/name`` for a top-level package, ``a/node_modules/b`` for one
    nested under ``a``. Links and the root project are left out."""
    packages = json.loads(text).get("packages", {})
    return {
        path.removeprefix(NODE_MODULES): entry["version"]
        for path, entry in packages.items()
        if path.startswith(NODE_MODULES) and not entry.get("link") and "version" in entry
    }


def npm_lock_problems(text: str) -> list[str]:
    """What makes a ``package-lock.json`` unfit to install with ``npm ci``: another lockfile
    version, or a package without a registry tarball and its integrity hash."""
    try:
        lock = json.loads(text)
    except json.JSONDecodeError as error:
        return [f"not JSON: {error}"]
    if lock.get("lockfileVersion") != NPM_LOCKFILE_VERSION:
        return [f"lockfileVersion {lock.get('lockfileVersion')!r}, not {NPM_LOCKFILE_VERSION}"]
    problems: list[str] = []
    for path, entry in sorted(lock.get("packages", {}).items()):
        if not path or entry.get("link"):
            continue
        if not str(entry.get("resolved", "")).startswith("https://registry.npmjs.org/"):
            problems.append(f"{path} is not resolved from the npm registry")
        if not str(entry.get("integrity", "")).startswith("sha512-"):
            problems.append(f"{path} has no sha512 integrity hash")
    return problems


def gradle_lock_entries(text: str) -> list[tuple[str, str, frozenset[str]]]:
    """``group:name``, version and configurations of each entry of a ``gradle.lockfile``."""
    entries: list[tuple[str, str, frozenset[str]]] = []
    for line in text.splitlines():
        match = _GRADLE_ENTRY.match(line.strip())
        if match:
            configurations = frozenset(match["configurations"].split(","))
            entries.append((f"{match['group']}:{match['name']}", match["version"], configurations))
    return entries


def gradle_lock_pins(text: str) -> dict[str, str]:
    """Versions of a ``gradle.lockfile`` by ``group:name``. A module locked at two versions in
    different configurations (compile and runtime) is keyed by its runtime version, what runs."""
    pins: dict[str, str] = {}
    for key, version, configurations in gradle_lock_entries(text):
        if GRADLE_RUNTIME_CONFIGURATION in configurations or key not in pins:
            pins[key] = version
    return pins


def gradle_verified(text: str) -> dict[str, set[str]]:
    """``group:name:version`` of each component of a verification metadata file, to the artifact
    names that have a SHA-256."""
    root = ElementTree.fromstring(text)  # noqa: S314 (a committed file Gradle wrote)
    verified: dict[str, set[str]] = {}
    for component in root.iter(f"{_GRADLE_NS}component"):
        key = ":".join(component.get(k, "") for k in ("group", "name", "version"))
        verified[key] = {
            artifact.get("name", "")
            for artifact in component.iter(f"{_GRADLE_NS}artifact")
            if artifact.find(f"{_GRADLE_NS}sha256") is not None
        }
    return verified


def gradle_lock_problems(lock: Path) -> list[str]:
    """What makes a layer's Gradle build unfit to install as locked: no build file next to the
    lock, no verification metadata, or a locked module without a SHA-256 for its artifacts."""
    problems: list[str] = []
    if lock.name != GRADLE_LOCK:
        problems.append(f"a Gradle lock is named {GRADLE_LOCK}")
    if not (lock.parent / GRADLE_BUILD).is_file():
        problems.append(f"no {GRADLE_BUILD} next to its lock")
    metadata = lock.parent / GRADLE_VERIFICATION
    if not metadata.is_file():
        return [*problems, f"no {GRADLE_VERIFICATION} next to its lock"]
    try:
        verified = gradle_verified(metadata.read_text("utf-8"))
    except ElementTree.ParseError as error:
        return [*problems, f"{GRADLE_VERIFICATION} is not XML: {error}"]
    entries = gradle_lock_entries(lock.read_text("utf-8"))
    if not entries:
        problems.append("the lock names no module")
    for key, version, _ in entries:
        if not verified.get(f"{key}:{version}"):
            problems.append(f"{key}:{version} has no SHA-256 in {GRADLE_VERIFICATION}")
    return problems


def lock_pins(lock_format: str, text: str) -> dict[str, str]:
    """A lock's versions by package key: the normalised name for requirements files, the install
    path for npm locks, ``group:name`` for Gradle locks."""
    if lock_format == "npm-package-lock":
        return npm_lock_pins(text)
    if lock_format == "gradle-lockfile":
        return gradle_lock_pins(text)
    return requirement_pins(text)


def lock_key(lock_format: str, name: str) -> str:
    """The key `lock_pins` gives a top-level package of this name."""
    return name if lock_format in ("npm-package-lock", "gradle-lockfile") else normalise(name)


def _package(raw: Doc) -> Package:
    return Package(raw["ecosystem"], raw["name"], raw["version"])


def obi_package() -> Package:
    """What layer OBI adds: the pinned OBI image, named by its tag."""
    image = pinned_images()[obi.IMAGE_KEY]
    return Package(obi.PACKAGE_ECOSYSTEM, image.name, image.tag)


def _obi_problems(subject: Subject) -> list[str]:
    """Layer OBI is L0 plus the pinned OBI image, and needs a runtime OBI can instrument."""
    layer = subject.layers.get(obi.LAYER)
    if layer is None:
        return []
    base = subject.layers.get(obi.BASE_LAYER)
    if base is None:
        return [f"{obi.LAYER}: needs layer {obi.BASE_LAYER}, whose image it runs"]
    problems: list[str] = []
    if layer.packages != (obi_package(),):
        problems.append(
            f"{obi.LAYER}: its packages must be the pinned OBI image, {obi_package().document()}"
        )
    if layer.lock != base.lock:
        problems.append(f"{obi.LAYER}: its lock must be {obi.BASE_LAYER}'s")
    if dict(layer.config) != dict(base.config):
        problems.append(f"{obi.LAYER}: its config must be {obi.BASE_LAYER}'s")
    if (layer.start, layer.bootstrap) != (base.start, base.bootstrap):
        problems.append(f"{obi.LAYER}: its start and bootstrap must be {obi.BASE_LAYER}'s")
    if subject.runtime_name not in obi.EXECUTABLES:
        problems.append(f"{obi.LAYER}: OBI is not set up for runtime {subject.runtime_name!r}")
    return problems


def lookup_key(ecosystem: str, name: str) -> str:
    """A package name as its ecosystem compares names: PEP 503 for PyPI, exact for npm."""
    return normalise(name) if ecosystem == "pypi" else name


def _lookup_problems(subject: Subject) -> list[str]:
    """``lookup.also`` names are written normalised, once, and differ from the package's own."""
    ecosystem = subject.package.ecosystem
    own = lookup_key(ecosystem, subject.package.name)
    problems = [
        f"lookup.also: {name!r} is not written as {ecosystem} normalises it"
        for name in subject.lookup_also
        if lookup_key(ecosystem, name) != name
    ]
    if own in subject.lookup_also:
        problems.append(f"lookup.also: {own!r} is the subject's own package")
    if len(set(subject.lookup_also)) != len(subject.lookup_also):
        problems.append("lookup.also: a name is listed twice")
    return problems


def _pipeline_name(runtime: Mapping[str, str]) -> str:
    """The pipeline ``runtime.pipeline`` names, else the runtime's first (unknown: empty)."""
    known = RUNTIMES.get(runtime["name"])
    default = next(iter(known.pipelines)) if known is not None else ""
    return runtime.get("pipeline", default)


def _runtime_problems(subject: Subject) -> list[str]:
    """A known runtime and pipeline, its lock format, and packages from its ecosystem."""
    runtime = RUNTIMES.get(subject.runtime_name)
    if runtime is None:
        return [f"runtime {subject.runtime_name!r} is not supported; known: {sorted(RUNTIMES)}"]
    if subject.pipeline_name not in runtime.pipelines:
        return [
            f"pipeline {subject.pipeline_name!r} is not one of runtime "
            f"{subject.runtime_name!r}'s: {sorted(runtime.pipelines)}"
        ]
    if subject.lock_format != runtime.lock_format:
        return [
            f"lock format {subject.lock_format!r} is not supported for runtime "
            f"{subject.runtime_name!r}, which locks with {runtime.lock_format!r}"
        ]
    packages = [("package", subject.package)] + [
        (layer.id, package)
        for layer in subject.layers.values()
        if layer.id != obi.LAYER
        for package in layer.packages
    ]
    return [
        f"{where}: {package.name} is a {package.ecosystem} package, not {runtime.ecosystem}"
        for where, package in packages
        if package.ecosystem != runtime.ecosystem
    ]


def _lock_problems(subject: Subject) -> list[str]:
    problems: list[str] = []
    npm = subject.lock_format == "npm-package-lock"
    pins_by_layer: dict[str, dict[str, str]] = {}
    for layer in subject.layers.values():
        if not layer.lock.is_file():
            problems.append(f"{layer.id}: no lock file {layer.lock}")
            continue
        text = layer.lock.read_text(encoding="utf-8")
        if npm:
            if layer.lock.name != "package-lock.json":
                problems.append(f"{layer.id}: an npm lock is named package-lock.json")
            if not (layer.lock.parent / NPM_MANIFEST).is_file():
                problems.append(f"{layer.id}: no {NPM_MANIFEST} next to its lock")
            found = npm_lock_problems(text)
            problems.extend(f"{layer.id}: {problem}" for problem in found)
            if found:
                continue
        if subject.lock_format == "gradle-lockfile":
            found = gradle_lock_problems(layer.lock)
            problems.extend(f"{layer.id}: {problem}" for problem in found)
            if found:
                continue
        pins = lock_pins(subject.lock_format, text)
        pins_by_layer[layer.id] = pins
        # OBI's package is an image, checked against its pin by _obi_problems.
        locked_packages = () if layer.id == obi.LAYER else layer.packages
        for package in (subject.package, *locked_packages):
            locked = pins.get(lock_key(subject.lock_format, package.name))
            if locked != package.version:
                problems.append(
                    f"{layer.id}: {package.name} is {package.version} in {SUBJECT_FILE} "
                    f"but {locked or 'absent'} in its lock"
                )
    base = pins_by_layer.get("L0")
    for layer_id, pins in sorted(pins_by_layer.items()):
        if base is None or layer_id == "L0":
            continue
        moved = sorted(name for name, version in base.items() if pins.get(name) != version)
        if moved:
            problems.append(f"{layer_id}: lock changes L0's pins of {moved}")
    return problems


def _setup(
    layer_id: str, raw: Doc, directory: Path, root: Path, runtime: str, problems: list[str]
) -> tuple[Path | None, tuple[SetupFile, ...]]:
    """The layer's bootstrap file and its manifest record; problems with it and its start.

    An unknown runtime is reported with the runtime's other problems, not here."""
    if runtime not in launcher.LAUNCHERS:
        return None, ()
    if "bootstrap" not in raw:
        found = launcher.start_problems(runtime, raw["start"], None)
        problems.extend(f"{layer_id}: {p}" for p in found)
        return None, ()
    path = (directory / raw["bootstrap"]).resolve()
    shared = (root / SHARED_DIR / runtime).resolve()
    if not (path.is_relative_to(directory) or path.is_relative_to(shared)):
        problems.append(
            f"{layer_id}: bootstrap {raw['bootstrap']} is outside the subject directory and "
            f"{SHARED_DIR}/{runtime}"
        )
        return None, ()
    if not path.is_file():
        problems.append(f"{layer_id}: no bootstrap file {raw['bootstrap']}")
        return None, ()
    problems.extend(
        f"{layer_id}: {p}" for p in launcher.start_problems(runtime, raw["start"], path.name)
    )
    record = SetupFile(
        path=f"{REPOSITORY_DIR}/{path.relative_to(root.resolve()).as_posix()}",
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    return path, (record,)


def _content(raw: Mapping[str, Any]) -> Content:
    off_env = tuple(EnvSetting(e["name"], e["value"]) for e in raw.get("off_env", ()))
    off_loses = tuple(raw.get("off_loses", ()))
    return Content(raw["captured"], raw["setting"], raw.get("off"), off_env, off_loses)


def _content_problems(layer_id: str, raw: Mapping[str, Any], has_setup: bool) -> list[str]:
    """A content declaration is about a set-up file's code or, with ``off_env``, the library's
    default; an off switch made of environment variables lists every one in ``off_env``."""
    problems: list[str] = []
    off = raw.get("off")
    off_env = raw.get("off_env", ())
    if not has_setup and not off_env:
        problems.append(f"{layer_id}: content is declared, but there is no set-up file")
    if raw["captured"] and not off:
        problems.append(f"{layer_id}: content is captured, but no off setting is declared")
    if off and ENV_ASSIGNMENT.search(off) and not off_env:
        problems.append(f"{layer_id}: content is turned off by variables, but off_env is missing")
    if raw.get("off_loses") and not raw["captured"]:
        problems.append(f"{layer_id}: off_loses is declared, but content is not captured")
    for setting in off_env:
        if f"{setting['name']}={setting['value']}" not in (off or ""):
            problems.append(f"{layer_id}: off does not say {setting['name']}={setting['value']}")
    return problems


def load_subject(subject_id: str, root: Path = CATALOGUE_DIR) -> Subject:
    """A catalogue entry, validated and checked against its files. Raises CatalogueError."""
    directory = (root / subject_id).resolve()
    path = directory / SUBJECT_FILE
    if not path.is_file():
        raise CatalogueError([f"no subject {subject_id!r} in {root}"])
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
        kind = validate(document)
    except (tomllib.TOMLDecodeError, DocumentError) as error:
        raise CatalogueError([f"{path}: {error}"]) from error
    if kind != "subject":
        raise CatalogueError([f"{path}: a {kind} document, not a subject"])

    problems: list[str] = []
    if document["id"] != subject_id:
        problems.append(f"{path}: id {document['id']!r} does not match its directory")
    if not (directory / DOCKERFILE).is_file():
        problems.append(f"{subject_id}: no {DOCKERFILE}")
    if document["runtime"]["image"] not in pinned_images():
        problems.append(f"{subject_id}: no pinned image {document['runtime']['image']!r}")
    latest = scenario_versions()
    unknown = sorted(set(document["scenarios"]) - set(latest))
    if unknown:
        problems.append(f"{subject_id}: unknown scenarios {unknown}")
    skipped = {s["scenario"]: s["reason"] for s in document.get("skipped", [])}
    unknown_skipped = sorted(set(skipped) - set(latest))
    if unknown_skipped:
        problems.append(f"{subject_id}: unknown skipped scenarios {unknown_skipped}")
    api = document.get("api", DEFAULT_API)
    unspoken = sorted(
        s
        for s in set(document["scenarios"]) & set(latest)
        if api not in scenario_apis(s, latest[s])
    )
    if unspoken:
        problems.append(f"{subject_id}: no {api} document for scenarios {unspoken}")

    layers: dict[str, Layer] = {}
    for layer_id, raw in sorted(document["layers"].items()):
        lock = (directory / raw["lock"]).resolve()
        if not lock.is_relative_to(directory):
            problems.append(f"{layer_id}: lock {raw['lock']} is outside the subject directory")
        bootstrap, files = _setup(
            layer_id, raw, directory, root, document["runtime"]["name"], problems
        )
        layers[layer_id] = Layer(
            id=layer_id,
            description=raw["description"],
            packages=tuple(_package(p) for p in raw["packages"]),
            config=dict(raw["config"]),
            lock=lock,
            image_layer=obi.BASE_LAYER if layer_id == obi.LAYER else layer_id,
            start=raw["start"],
            bootstrap=bootstrap,
            files=files,
            content=_content(raw["content"]) if "content" in raw else None,
        )
        if "content" in raw:
            problems += _content_problems(layer_id, raw["content"], bootstrap is not None)
    subject = Subject(
        id=document["id"],
        title=document["title"],
        family=Family(**document["family"]),
        language=document["language"],
        package=_package(document["package"]),
        runtime_name=document["runtime"]["name"],
        runtime_image=document["runtime"]["image"],
        pipeline_name=_pipeline_name(document["runtime"]),
        lock_format=document["lock_format"],
        scenarios=tuple(document["scenarios"]),
        layers=layers,
        not_applicable={n["check"]: n["reason"] for n in document["not_applicable"]},
        directory=directory,
        skipped=skipped,
        api=api,
        lookup_hint=document.get("lookup", {}).get("hint"),
        lookup_also=tuple(document.get("lookup", {}).get("also", ())),
        agent_entrypoint=document.get("agent_entrypoint", "agent"),
        beta={b["scenario"]: b["api"] for b in document.get("beta", [])},
    )
    if not problems:
        problems = _runtime_problems(subject) + _lookup_problems(subject)
    if not problems:
        problems = _obi_problems(subject) + _lock_problems(subject)
    if problems:
        raise CatalogueError(problems)
    return subject


def subject_ids(root: Path = CATALOGUE_DIR) -> list[str]:
    """Every directory of the catalogue with a subject file, sorted."""
    if not root.is_dir():
        return []
    return sorted(p.parent.name for p in root.glob(f"*/{SUBJECT_FILE}"))
