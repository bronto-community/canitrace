"""Recipes: what a subject gets and how to set it up, as ``canitrace.recipe/1`` (ADR-0027, Phase 4).

``document`` builds one subject's document from its catalogue entry, the layers' dependency
files and locks, and its committed results; nothing in it is written by hand except the
catalogue's ``family``. A recipe is built for the verdict's layer and, when that runs outside
the process (OBI), for the best layer inside it. Every value comes from the setup data a run
recorded or the catalogue declares and the manifests confirm:

- ``install``: the layer's direct requirements (``requirements.in`` with the files it includes
  by ``-r``, or ``package.json`` dependencies) without the subject's own package, at the
  versions its lock resolved. ``pipeline`` packages are the runtime's OpenTelemetry pipeline
  (``catalogue.RUNTIMES``), ``layer`` packages what the layer adds to L0, ``app`` packages the
  other packages the measured application had, shown and not installed. Then, as ``layer``
  packages marked ``transitive``, the OpenTelemetry packages the layer's requirements brought
  into its lock at the versions measured: a range would let them drift, and they decide the
  telemetry.
- ``env``: the layer's configuration as the manifests recorded it, then the two variables the
  sandbox set for the application that a user sets to their own: the exporter endpoint and,
  unless the layer sets it, the service name.
- ``bootstrap``: the layer's set-up file, byte for byte, with the path and SHA-256 the
  manifests recorded; ``start``: the layer's start command, ``{entrypoint}`` for the user's
  file; for OBI the sidecar, its image by digest, its capabilities and its configuration
  without the harness's keys and endpoints (``runner.obi.deployment_config``).

Harness-only parts. Nothing is cut out of a set-up file: ADR-0029 moved every harness part
(failure counting, the service name, the layer dispatch) into the drivers, and the file a recipe
shows must be the one measured, so its digest is checked against the manifests and its content
is never edited. Instead the build refuses a set-up file that mentions the harness
(``HARNESS_WORDS``). The rest of the harness lives in places a recipe does not read: the
interpreter flags the runner adds to ``start`` (``runner.launcher``), the sandbox wiring
(``CANITRACE_*`` variables, provider base URLs and keys) and OBI's gate and timing keys. The
service name the sandbox chose is marked ``substitute``.

A layer gets no recipe when its runs did not record the setup (results measured before
ADR-0029): there is nothing to check the catalogue against. A recorded setup that differs from
the catalogue is refused earlier, with the other catalogue problems (``canitrace.site``).
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from canitrace.catalogue import (
    RUNTIMES,
    Content,
    Layer,
    Subject,
    lock_key,
    lock_pins,
    lookup_key,
)
from canitrace.catalogue import pipeline as catalogue_pipeline
from canitrace.documents import DocumentError, validate
from canitrace.evidence import release_tag
from canitrace.results import Entry
from canitrace.runner import launcher, obi, plan
from canitrace.site.checks import AREA_TITLES, Summed, area, check_order, summed
from canitrace.site.fresh import stale_after
from canitrace.site.markup import layer_page_path, layers_page_path, subject_dir
from canitrace.site.score import in_process, percent, score
from canitrace.site.setups import OUT_OF_THE_BOX, outside, setup
from canitrace.site.verdict import Standing, Verdict, is_pre_release, standing, verdict

Doc = dict[str, Any]
Scenario = tuple[str, int]

SCHEMA = "canitrace.recipe/1"
HARNESS_WORDS = ("canitrace", "driver", "sandbox", "mock", "collector")
"""Words that mark harness code. A set-up file is user code (ADR-0029); one with any of these,
in any case, is refused rather than shown."""
ENTRY_FILES = {"python": "app.py", "node": "app.js", "java": "app.jar"}
"""What pages write for ``{entrypoint}``. The documents keep the placeholder."""
JAVAAGENT_GROUP = "io.opentelemetry.javaagent:"
"""Modules attached with -javaagent: a recipe lists them, they are not on the classpath."""
ENDPOINT = "OTEL_EXPORTER_OTLP_ENDPOINT"
SUBSTITUTE = frozenset({plan.SERVICE_NAME_ENV})
"""Variables whose measured value is the sandbox's choice, for the user to replace."""
GLOSSARY = {
    "ANTHROPIC_LOG": "The SDK's log level.",
    "ANTHROPIC_OPEN_TELEMETRY": "Whether the SDK's own tracing is on.",
    "ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE": "Whether prompts and replies are recorded.",
    "LANGSMITH_OTEL_ENABLED": "Whether LangSmith traces with OpenTelemetry.",
    "LANGSMITH_OTEL_ONLY": "Whether LangSmith sends only to OpenTelemetry.",
    "LANGSMITH_TRACING": "Whether LangSmith tracing is on.",
    "LOGFIRE_CONSOLE": "Whether Logfire prints spans to the console.",
    "LOGFIRE_SEND_TO_LOGFIRE": "Whether Logfire also sends to its own service.",
    "OPENAI_LOG": "The SDK's log level.",
    ENDPOINT: "Where your collector or backend receives OTLP/HTTP.",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "How OTLP is sent.",
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": (
        "Whether prompts and replies are recorded."
    ),
    plan.SERVICE_NAME_ENV: "Your service's name.",
}
"""What a variable does, by name only: a fixed list, never taken from a subject."""
CONTENT_SETTINGS: Mapping[str, Mapping[str, bool]] = {
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": {
        "no_content": False,
        "false": False,
        "span_only": True,
        "event_only": True,
        "span_and_event": True,
        "true": True,
    },
    "ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE": {"metadata_only": False, "content": True},
}
"""Settings that say whether message content is recorded, and what each value means."""
_REQUIREMENT = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[(?P<extras>[A-Za-z0-9._,-]+)\])?(?:==\S+)?$"
)
_VERSION = re.compile(r"^v?(?P<major>[0-9]+)\.(?P<minor>[0-9]+)")


class RecipeError(ValueError):
    """A recipe cannot be built from the setup data."""


# --- install --------------------------------------------------------------------------------


def _requirements_in(path: Path, seen: frozenset[Path] = frozenset()) -> list[tuple[str, str]]:
    """Name and extras of each requirement in a ``requirements.in``, following ``-r``."""
    if path in seen or not path.is_file():
        raise RecipeError(f"{path}: missing, or included twice")
    found: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-c "):
            continue
        if line.startswith("-r "):
            found += _requirements_in((path.parent / line[3:].strip()).resolve(), seen | {path})
            continue
        match = _REQUIREMENT.match(line)
        if match is None:
            raise RecipeError(f"{path}: cannot read requirement {line!r}")
        found.append((match["name"], match["extras"] or ""))
    return found


_GRADLE_DEPENDENCY = re.compile(
    r'^\s*(?:implementation|api|runtimeOnly|agent)\("(?P<name>[\w.-]+:[\w.-]+)(?::[^"]*)?"\)', re.M
)
"""A module a build.gradle.kts declares (not a platform, whose BOM is no package of the app)."""


def direct_requirements(subject: Subject, layer: Layer) -> dict[str, tuple[str, str]]:
    """The layer's direct requirements by lock key: the name as written and its extras."""
    if subject.lock_format == "npm-package-lock":
        manifest = json.loads((layer.lock.parent / "package.json").read_text(encoding="utf-8"))
        names = sorted(cast(dict[str, str], manifest.get("dependencies", {})))
        return {lock_key(subject.lock_format, n): (n, "") for n in names}
    if subject.lock_format == "gradle-lockfile":
        build = (layer.lock.parent / "build.gradle.kts").read_text(encoding="utf-8")
        modules = sorted({m["name"] for m in _GRADLE_DEPENDENCY.finditer(build)})
        return {lock_key(subject.lock_format, n): (n, "") for n in modules}
    found = _requirements_in(layer.lock.parent / "requirements.in")
    return {lock_key(subject.lock_format, name): (name, extras) for name, extras in found}


OPENTELEMETRY_NAMESPACES = {
    "requirements-txt": ("opentelemetry-",),
    "npm-package-lock": ("@opentelemetry/",),
    "gradle-lockfile": ("io.opentelemetry:", "io.opentelemetry."),
}
"""Lock keys of the OpenTelemetry project's packages, by lock format."""
_GRADLE_PLATFORM = re.compile(r'platform\("(?P<name>[\w.-]+:[\w.-]+)(?::[^"]*)?"\)')


def transitive(subject: Subject, layer: Layer, pins: Mapping[str, str]) -> dict[str, str]:
    """The OpenTelemetry packages the layer's requirements brought into its lock, by lock key:
    in the layer's lock, not a direct requirement or a platform, and not in the base layer's
    lock at the same version. Their versions decide the telemetry, and the direct requirements'
    ranges admit others: ``opentelemetry-instrumentation-genai-openai==1.3b0`` takes any
    ``opentelemetry-util-genai`` below 2, and util-genai 1.4b0 records other token metrics. So a
    recipe pins them at the versions measured. Packages npm nests under another are left out:
    a dependency file cannot pin them."""
    base_layer = subject.layers.get(OUT_OF_THE_BOX)
    if base_layer is not None and base_layer.lock == layer.lock:
        return {}
    base = (
        lock_pins(subject.lock_format, base_layer.lock.read_text(encoding="utf-8"))
        if base_layer is not None
        else {}
    )
    direct = set(direct_requirements(subject, layer))
    if subject.lock_format == "gradle-lockfile":
        build = (layer.lock.parent / "build.gradle.kts").read_text(encoding="utf-8")
        direct |= {m["name"] for m in _GRADLE_PLATFORM.finditer(build)}
    namespaces = OPENTELEMETRY_NAMESPACES[subject.lock_format]
    return {
        key: version
        for key, version in sorted(pins.items())
        if key.startswith(namespaces)
        and "/node_modules/" not in key
        and key not in direct
        and base.get(key) != version
    }


def _pin(package: Doc) -> str:
    extras = f"[{','.join(package['extras'])}]" if package.get("extras") else ""
    return f"{package['name']}{extras}"


def install_command(ecosystem: str, packages: Sequence[Doc]) -> str:
    """Exact pins of the packages to install, as one command."""
    chosen = [p for p in packages if p["role"] != "app"]
    if ecosystem == "maven":
        return "\n".join(
            f"// javaagent, not on the classpath: {p['name']}:{p['version']}"
            if p["name"].startswith(JAVAAGENT_GROUP)
            else f'implementation("{p["name"]}:{p["version"]}")'
            for p in chosen
        )
    if ecosystem == "npm":
        return "npm install --save-exact " + " ".join(f"{_pin(p)}@{p['version']}" for p in chosen)
    return "pip install " + " ".join(f"'{_pin(p)}=={p['version']}'" for p in chosen)


def _repo_path(subject: Subject, path: Path) -> str:
    return f"subjects/{path.relative_to(subject.directory.parent).as_posix()}"


def install(subject: Subject, layer: Layer, manifests: Sequence[Doc]) -> Doc:
    runtime = RUNTIMES[subject.runtime_name]
    packages_of_pipeline = catalogue_pipeline(subject).packages
    pins = lock_pins(subject.lock_format, layer.lock.read_text(encoding="utf-8"))
    mine = direct_requirements(subject, layer)
    base_layer = subject.layers.get(OUT_OF_THE_BOX)
    base = direct_requirements(subject, base_layer) if base_layer else {}
    pipeline = {lock_key(subject.lock_format, n) for n in packages_of_pipeline}
    if missing := sorted(pipeline - set(mine)):
        raise RecipeError(f"{subject.id} {layer.id}: the pipeline lacks {missing}")
    groups: dict[str, list[Doc]] = {"pipeline": [], "layer": [], "app": []}
    for key, (name, extras) in mine.items():
        if key == lock_key(subject.lock_format, subject.package.name):
            continue
        if key not in pins:
            raise RecipeError(f"{subject.id} {layer.id}: {name} is not in its lock")
        role = "pipeline" if key in pipeline else "app" if key in base else "layer"
        package: Doc = {
            "name": name,
            "version": pins[key],
            "role": role,
            "pre_release": is_pre_release(pins[key]),
        }
        if extras:
            package["extras"] = extras.split(",")
        groups[role].append(package)
    for key, version in transitive(subject, layer, pins).items():
        groups["layer"].append(
            {
                "name": key,
                "version": version,
                "role": "layer",
                "pre_release": is_pre_release(version),
                "transitive": True,
            }
        )
    added = {(lock_key(subject.lock_format, p["name"]), p["version"]) for p in groups["layer"]}
    declared = {
        (lock_key(subject.lock_format, p.name), p.version)
        for p in layer.packages
        if p.ecosystem == runtime.ecosystem
    }
    if not declared <= added:
        raise RecipeError(f"{subject.id} {layer.id}: declared packages {sorted(declared - added)}")
    packages = [p for role in groups.values() for p in sorted(role, key=lambda p: p["name"])]
    lock = manifests[0]["lock"]
    return {
        "ecosystem": runtime.ecosystem,
        "requires": subject.package.document(),
        "packages": packages,
        "command": install_command(runtime.ecosystem, packages),
        "lock": {
            "format": lock["format"],
            "path": _repo_path(subject, layer.lock),
            "sha256": lock["sha256"],
        },
    }


# --- environment, set-up file and start -----------------------------------------------------


def env(manifests: Sequence[Doc]) -> list[Doc]:
    """The layer's configuration as recorded, then what the user supplies."""
    configs = {json.dumps(m["layer"]["config"], sort_keys=True) for m in manifests}
    if len(configs) != 1:
        raise RecipeError("the runs of one layer recorded different configurations")
    config = cast(dict[str, plan.Config], manifests[0]["layer"]["config"])
    found: list[Doc] = []
    for name, value in sorted(config.items()):
        found.append(
            {
                "name": name,
                "value": plan.env_value(value),
                "origin": "layer",
                "substitute": name in SUBSTITUTE,
            }
        )
    wiring = [n for n in (plan.SERVICE_NAME_ENV, ENDPOINT) if n not in config]
    found += [{"name": n, "value": None, "origin": "wiring", "substitute": True} for n in wiring]
    for variable in found:
        if variable["name"] in GLOSSARY:
            variable["note"] = GLOSSARY[variable["name"]]
    return found


def harness_words(text: str) -> list[str]:
    lowered = text.lower()
    return [w for w in HARNESS_WORDS if w in lowered]


def _launcher_name(subject: Subject, start: str) -> str:
    """What sets telemetry up when there is no set-up file: a command before the interpreter, or
    the module a Node.js start preloads."""
    words = start.split(" ")
    first = words[0]
    if first != launcher.LAUNCHERS[subject.runtime_name].interpreter:
        return first
    for word in words:
        if word.startswith("--import="):
            return word.removeprefix("--import=")
        if word.startswith("-javaagent:"):
            return f"The Java agent ({word.removeprefix('-javaagent:')})"
    return catalogue_pipeline(subject).setup or "The start command"


def bootstrap(subject: Subject, layer: Layer) -> Doc:
    if layer.bootstrap is None:
        name = _launcher_name(subject, layer.start)
        return {
            "needed": False,
            "reason": (
                f"{name} sets up the OpenTelemetry SDK, the OTLP exporters and the "
                "instrumentation from the environment before your code runs."
            ),
        }
    content = layer.bootstrap.read_text(encoding="utf-8")
    if found := harness_words(content):
        raise RecipeError(f"{subject.id} {layer.id}: the set-up file mentions {found}")
    (source,) = layer.files
    runtime = launcher.LAUNCHERS[subject.runtime_name]
    loads = runtime.loads_bootstrap
    if runtime.compiled_suffix is not None and source.name.endswith(runtime.compiled_suffix):
        name = source.name.removesuffix(runtime.compiled_suffix)
        place = (
            f"With your application's sources, in the package telemetry. Load it first in your "
            f'main method, before anything else: Class.forName("telemetry.{name}")'
        )
    elif loads == "preload":
        place = "Next to your entry point. The start command loads it."
    elif loads == "working-directory":
        # Spring Boot reads application.properties from the classpath (src/main/resources/ in
        # a Gradle or Maven project, so it is in the jar) and from the directory the
        # application starts in; the measured runs used the latter.
        place = (
            f"In src/main/resources/{source.name}, merged into the one already there, or in the "
            "directory the application starts in. Spring Boot reads both."
        )
    else:
        module = source.name.removesuffix(".py")
        place = f"Next to your entry point. Import it before anything else: import {module}"
    return {
        "needed": True,
        "file": source.name,
        "place": place,
        "language": subject.language,
        "content": content,
        "source": source.document(),
    }


def _command(subject: Subject, layer: Layer) -> Doc:
    return {
        "kind": "command",
        "command": layer.start,
        "replaces": launcher.LAUNCHERS[subject.runtime_name].plain_start,
    }


def start(subject: Subject, layer: Layer, manifests: Sequence[Doc]) -> Doc:
    if not outside(layer.id):
        return _command(subject, layer)
    sidecars = {json.dumps(m["layer"]["sidecar"], sort_keys=True) for m in manifests}
    if len(sidecars) != 1:
        raise RecipeError(f"{subject.id} {layer.id}: the runs recorded different sidecars")
    sidecar = manifests[0]["layer"]["sidecar"]
    return {
        "kind": "sidecar",
        "image": sidecar["image"],
        "platform": "linux",
        "capabilities": sorted(sidecar["capabilities"]),
        "shares": ["pid"],
        "config": obi.deployment_config(sidecar["config"]),
        "app": _command(subject, layer),
    }


def recorded(layer: Layer, manifests: Sequence[Doc]) -> bool:
    """Whether every run recorded the layer's setup (ADR-0029), so that a recipe can be checked
    against it: the start command, the set-up file and, for a sidecar, its capabilities."""
    files = [f.document() for f in layer.files]
    for manifest in manifests:
        found = manifest["layer"]
        if found.get("start") != layer.start or found.get("files", []) != files:
            return False
        if outside(layer.id) and "capabilities" not in found.get("sidecar", {}):
            return False
    return bool(manifests)


# --- what it gets ---------------------------------------------------------------------------


def scenario_id(scenario: Scenario) -> str:
    return f"{scenario[0]}/{scenario[1]}"


def _lower(title: str) -> str:
    return title[:1].lower() + title[1:]


def _summary(checks: Sequence[Summed]) -> str:
    good = [c for c in checks if c.everywhere]
    groups: dict[str, list[str]] = {}
    for check in good:
        groups.setdefault(area(check.check), []).append(_lower(check.title))
    parts = [
        f"{_lower(AREA_TITLES.get(prefix, prefix))} ({' · '.join(names)})"
        for prefix, names in sorted(groups.items(), key=lambda i: check_order(i[0] + "."))
    ]
    text = f"{len(good)} of {len(checks)} checks pass in every scenario"
    text += f": {'; '.join(parts)}." if parts else "."
    gaps = len(checks) - len(good)
    if gaps == 0:
        return text + " No gaps."
    return text + (" 1 check has gaps." if gaps == 1 else f" {gaps} checks have gaps.")


def expect_content(config: Mapping[str, plan.Config], declared: Content | None = None) -> Doc:
    """From the variable that decides it, else from what the catalogue declares for a set-up
    file whose code (or the library's default) decides it; null when neither says. When content
    is captured, ``off`` is the setting that turns it off: the variable's first value that leaves
    it off, or the declared code or text (ADR-0029, amendment of 2026-12-15). ``off_env`` lists
    the environment variables that switch is made of, each with its value, for an agent to set
    every one; null when it is code or nothing is captured."""
    for name, values in sorted(CONTENT_SETTINGS.items()):
        if name in config:
            if declared is not None:
                raise RecipeError(f"message content is decided by {name} and declared as well")
            value = plan.env_value(config[name])
            captured = values.get(value)
            off = next(v for v, on in values.items() if not on) if captured else None
            return {
                "captured": captured,
                "setting": f"{name}={value}",
                "off": f"{name}={off}" if off is not None else None,
                "off_env": [{"name": name, "value": off}] if off is not None else None,
                "scored": False,
            }
    if declared is not None:
        if declared.captured and not declared.off:
            raise RecipeError(f"message content is captured by {declared.setting} with no off")
        off_env = [{"name": e.name, "value": e.value} for e in declared.off_env]
        return {
            "captured": declared.captured,
            "setting": declared.setting,
            "off": declared.off if declared.captured else None,
            "off_env": off_env if declared.captured and off_env else None,
            "scored": False,
        }
    return {"captured": None, "setting": None, "off": None, "off_env": None, "scored": False}


def expect(entries: Sequence[Entry], layer: Layer | None = None) -> Doc:
    checks = summed(entries)
    gaps: list[Doc] = []
    for check in checks:
        if check.everywhere:
            continue
        groups: dict[tuple[str, str], list[str]] = {}
        for scenario, outcome, observed in check.outcomes:
            if outcome != "pass":
                groups.setdefault((outcome, observed), []).append(scenario_id(scenario))
        for (outcome, observed), scenarios in groups.items():
            gaps.append(
                {
                    "check": check.check,
                    "title": check.title,
                    "area": area(check.check),
                    "outcome": outcome,
                    "scenarios": scenarios,
                    "observed": observed or None,
                }
            )
    content = expect_content(
        entries[0].manifests[0]["layer"]["config"], layer.content if layer else None
    )
    content["off_loses"] = _off_loses(checks, layer.content if layer else None, content)
    return {
        "summary": _summary(checks),
        "get": [
            {"check": c.check, "title": c.title, "area": area(c.check)}
            for c in checks
            if c.everywhere
        ],
        "gaps": gaps,
        "content": content,
    }


def _off_loses(
    checks: Sequence[Summed], declared: Content | None, content: Doc
) -> list[Doc] | None:
    """The checks the content ``off`` setting is declared to lose, with the capability passes
    each had as measured: what applying the recipe with content off costs."""
    if declared is None or not declared.off_loses or content["captured"] is not True:
        return None
    by_id = {c.check: c for c in checks}
    unknown = sorted(set(declared.off_loses) - set(by_id))
    if unknown:
        raise RecipeError(f"off_loses names checks the layer was not scored on: {unknown}")
    return [
        {
            "check": check,
            "title": by_id[check].title,
            "passes": sum(1 for _, outcome, _ in by_id[check].outcomes if outcome == "pass"),
        }
        for check in declared.off_loses
    ]


def _names(packages: Iterable[Doc]) -> str:
    return ", ".join(f"{p['name']} {p['version']}" for p in packages)


CAVEAT_LENGTH = 400
"""The longest caveat text recipe.v1.json allows."""


def _pre_release_text(packages: Sequence[Doc], how: str) -> str:
    """Names every pre-release package, or as many as fit in a caveat and how many more."""
    text = f"Pre-release packages: {_names(packages)}. {how}"
    shown = len(packages)
    while len(text) > CAVEAT_LENGTH and shown > 1:
        shown -= 1
        rest = len(packages) - shown
        text = f"Pre-release packages: {_names(packages[:shown])} and {rest} more. {how}"
    return text


DUPLICATE_CALL_SPANS = ("span.single", "dup.call_span")
"""The check that a model call has one call span: rubric 1's, then rubric 2's (ADR-0031)."""


def caveats(
    install_doc: Doc, layer: str, expect_doc: Doc, beta: Sequence[tuple[str, str]] = ()
) -> list[Doc]:
    """``beta``: the recipe's scenarios whose driver uses a beta API, with that API."""
    found: list[Doc] = []
    # The layer's own packages; those they bring in are named with them, not on their own.
    added = [p for p in install_doc["packages"] if p["role"] == "layer" and not p.get("transitive")]
    pre = [p for p in added if p["pre_release"]]
    if not added and is_pre_release(install_doc["requires"]["version"]):
        pre = [install_doc["requires"]]
    if pre:
        how = (
            "Exact pins install them without --pre."
            if install_doc["ecosystem"] == "pypi"
            else "Expect changes between releases."
        )
        found.append({"kind": "pre-release", "text": _pre_release_text(pre, how)})
    for scenario, api in beta:
        found.append(
            {
                "kind": "pre-release",
                "text": (
                    f"Pre-release API: {scenario} runs {api}, which the SDK marks beta. "
                    "Expect changes between releases."
                ),
            }
        )
    if outside(layer):
        found.append(
            {
                "kind": "out-of-process",
                "text": (
                    "Runs as a privileged container next to your application, on Linux only, "
                    "sharing its PID namespace. You change the deployment, not the code."
                ),
            }
        )
    doubles = [
        g
        for g in expect_doc["gaps"]
        if g["check"] in DUPLICATE_CALL_SPANS and g["outcome"] == "fail"
    ]
    losses: list[Doc] = expect_doc["content"].get("off_loses") or []
    if losses:
        lost = sum(int(loss["passes"]) for loss in losses)
        names = " and ".join(f"{str(loss['title']).lower()} ({loss['check']})" for loss in losses)
        found.append(
            {
                "kind": "content-off",
                "text": (
                    f"Turning message content off ({expect_doc['content']['off']}) also drops "
                    f"{names}, so it passes {lost} capability checks fewer than measured."
                ),
            }
        )
    if doubles:
        notes = sorted({g["observed"] for g in doubles if g["observed"]})
        detail = f" ({'; '.join(notes)})" if notes else ""
        found.append(
            {
                "kind": "duplicate-spans",
                "text": f"More than one span per model call in some scenarios{detail}.",
            }
        )
    return found


def evidence(entries: Sequence[Entry]) -> list[Doc]:
    return [
        {
            "scenario": scenario_id(entry.scenario),
            "result_sha256": entry.result_sha256,
            "bundles": [
                {"digest": digest, "release": release_tag(index, digest)}
                for digest, index in zip(
                    entry.result["inputs"]["evidence"], entry.indexes, strict=True
                )
            ],
        }
        for entry in sorted(entries, key=lambda e: e.scenario)
    ]


# --- the document ---------------------------------------------------------------------------


def _count(passed: int, scored: int) -> Doc:
    return {"passed": passed, "scored": scored}


def standing_doc(found: Standing) -> Doc:
    return {
        "layer": found.layer,
        "capability": _count(found.capability, found.capability_of),
        "conformance": _count(found.conformance, found.conformance_of),
        "percent": percent(found.capability, found.capability_of),
    }


def _dates(entries: Iterable[Entry]) -> Doc:
    days = sorted({m["created_at"][:10] for e in entries for m in e.manifests})
    return {"from": days[0], "to": days[-1]}


def _runs(layer: str) -> str:
    return "sidecar" if outside(layer) else "in-process"


def recipe(subject: Subject, entries: Sequence[Entry], found: Standing, role: str) -> Doc | None:
    """The recipe for one layer of the subject, or None when its runs did not record the setup.
    Raises RecipeError when the setup data does not add up."""
    mine = [e for e in entries if e.layer == found.layer]
    layer = subject.layer(found.layer)
    manifests = [m for e in mine for m in e.manifests]
    if not recorded(layer, manifests):
        return None
    install_doc = install(subject, layer, manifests)
    expect_doc = expect(mine, layer)
    measured = {e.scenario[0] for e in mine}
    beta = [(s, api) for s, api in sorted(subject.beta.items()) if s in measured]
    return {
        "role": role,
        "layer": found.layer,
        "title": setup(found.layer).name,
        "runs": _runs(found.layer),
        "standing": standing_doc(found),
        "measured": _dates(mine),
        "install": install_doc,
        "env": env(manifests),
        "bootstrap": bootstrap(subject, layer),
        "start": start(subject, layer, manifests),
        "expect": expect_doc,
        "caveats": caveats(install_doc, found.layer, expect_doc, beta),
        "evidence": evidence(mine),
    }


def recipes(subject: Subject, entries: Sequence[Entry], found: Verdict | None) -> list[Doc]:
    """The verdict's recipe and, when it runs outside the process, the best one inside it."""
    if found is None:
        return []
    made = [recipe(subject, entries, found.winner, "recommended")]
    if outside(found.winner.layer):
        inside = in_process(entries)
        if inside is not None:
            made.append(recipe(subject, entries, inside.winner, "in_process"))
    return [r for r in made if r is not None]


def lookup(subject: Subject) -> Doc:
    """How a dependency leads here: the package's name as its ecosystem normalises it, then the
    catalogue's ``lookup.also``; the versions from the measured one up to the next major (next
    minor below 1.0); the catalogue's ``lookup.hint``."""
    package = subject.package
    match = _VERSION.match(package.version)
    if match is None:
        raise RecipeError(f"{subject.id}: cannot read version {package.version!r}")
    major, minor = int(match["major"]), int(match["minor"])
    basis = "same-minor" if major == 0 else "same-major"
    names = [lookup_key(package.ecosystem, package.name), *subject.lookup_also]
    if package.ecosystem == "maven":
        upper = f"{major}.{minor + 1}" if major == 0 else f"{major + 1}"
        range_ = f"[{package.version},{upper})"
    elif package.ecosystem == "npm":
        upper = f"{major}.{minor + 1}.0" if major == 0 else f"{major + 1}.0.0"
        range_ = f">={package.version} <{upper}"
    else:
        upper = f"{major}.{minor + 1}" if major == 0 else f"{major + 1}"
        range_ = f">={package.version},<{upper}"
    return {"names": names, "range": range_, "basis": basis, "hint": subject.lookup_hint}


def _lacks(winner: list[Summed], mine: list[Summed]) -> list[str]:
    good = {c.check: {s for s, o, _ in c.outcomes if o == "pass"} for c in mine}
    return sorted(
        (
            c.check
            for c in winner
            if any(o == "pass" and s not in good.get(c.check, set()) for s, o, _ in c.outcomes)
        ),
        key=check_order,
    )


def _lost_on(found: Standing, winner: Standing) -> str:
    if found.capability != winner.capability:
        return "capability"
    if found.conformance != winner.conformance:
        return "conformance"
    return "preference"


def layers(subject: Subject, entries: Sequence[Entry], found: Verdict | None) -> list[Doc]:
    """Every measured layer, compared ones by rank first, then the others by id."""
    by_layer: dict[str, list[Entry]] = {}
    for entry in sorted(entries, key=lambda e: (e.layer, e.scenario)):
        by_layer.setdefault(entry.layer, []).append(entry)
    scenarios = sorted({e.scenario for e in entries})
    compared = sorted(
        (
            standing(layer, group)
            for layer, group in by_layer.items()
            if sorted(e.scenario for e in group) == scenarios
        ),
        key=Standing.key,
    )
    others = sorted(set(by_layer) - {s.layer for s in compared})
    winner = summed(by_layer[found.winner.layer]) if found else []
    rows: list[Doc] = []
    for rank, mine in [(i + 1, s) for i, s in enumerate(compared)] + [
        (None, standing(layer, by_layer[layer])) for layer in others
    ]:
        is_winner = found is not None and mine.layer == found.winner.layer
        lost = (
            None if (found is None or rank is None or is_winner) else _lost_on(mine, found.winner)
        )
        rows.append(
            {
                "layer": mine.layer,
                "title": setup(mine.layer).name,
                "runs": _runs(mine.layer),
                "compared": rank is not None,
                "rank": rank,
                "capability": _count(mine.capability, mine.capability_of),
                "conformance": _count(mine.conformance, mine.conformance_of),
                "percent": percent(mine.capability, mine.capability_of),
                "lost_on": lost,
                "lacks": [] if is_winner else _lacks(winner, summed(by_layer[mine.layer])),
                "page": layer_page_path(subject.id, mine.layer),
            }
        )
    return rows


def _runtime_version(entries: Sequence[Entry], found: Verdict | None) -> str:
    """The runtime the recommended layer ran on (any layer's without a verdict)."""
    if found is not None:
        entries = [e for e in entries if e.layer == found.winner.layer]
    versions = sorted(
        {m["environment"]["runtime"]["version"] for e in entries for m in e.manifests}
    )
    if len(versions) != 1:
        raise RecipeError(f"the runs ran on several runtime versions: {versions}")
    return versions[0]


def _one(values: Iterable[str], what: str) -> str:
    found = sorted(set(values))
    if len(found) != 1:
        raise RecipeError(f"the results were scored with several {what}: {found}")
    return found[0]


def document(subject: Subject, entries: Sequence[Entry], evidence_url: str | None = None) -> Doc:
    """The subject's ``canitrace.recipe/1`` document, validated. Raises RecipeError."""
    found = verdict(entries, subject.beta)
    scored = score(entries, found)
    inside = in_process(entries) if found and outside(found.winner.layer) else None
    inputs = [e.result["inputs"] for e in entries]
    measured = _dates(entries)
    doc: Doc = {
        "schema": SCHEMA,
        "subject": {
            "id": subject.id,
            "title": subject.title,
            "family": {
                "id": subject.family.id,
                "title": subject.family.title,
                "kind": subject.family.kind,
            },
            "language": subject.language,
            "runtime": {"name": subject.runtime_name, "version": _runtime_version(entries, found)},
            "package": subject.package.document(),
            "api": subject.api,
            "lookup": lookup(subject),
        },
        "rubric": {
            "version": _one((i["rubric"] for i in inputs), "rubrics"),
            "semconv": _one((i["semconv"] for i in inputs), "semantic conventions"),
        },
        "scenarios": [scenario_id(s) for s in sorted({e.scenario for e in entries})],
        "measured": measured,
        "stale_after": stale_after(measured["from"]),
        "score": {
            "axis": "capability",
            "out_of_box": standing_doc(scored.out_of_the_box) if scored.out_of_the_box else None,
            "recommended": standing_doc(scored.best) if scored.best else None,
            "gain": scored.gain if scored.best and scored.out_of_the_box else 0,
            "in_process": standing_doc(inside.winner) if inside else None,
        },
        "verdict": None
        if found is None
        else {
            "layer": found.winner.layer,
            "decided_by": found.decided_by,
            "runner_up": found.runner_up.layer if found.runner_up else None,
            "not_compared": list(found.not_compared),
        },
        "recipes": recipes(subject, entries, found),
        "layers": layers(subject, entries, found),
        "links": {
            "page": f"{subject_dir(subject.id)}/",
            "layers": layers_page_path(subject.id),
            "evidence_base": evidence_url,
        },
    }
    try:
        validate(doc)
    except DocumentError as error:
        raise RecipeError(f"{subject.id}: the recipe does not fit its schema: {error}") from error
    return doc
